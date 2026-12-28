package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	tea "github.com/charmbracelet/bubbletea"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

func (m model) Init() tea.Cmd {
	return tea.Batch(loadJobsCmd(m.runner, m.scopeDir), tickCmd())
}

func tickCmd() tea.Cmd {
	return tea.Tick(time.Second, func(t time.Time) tea.Msg {
		return tickMsg(t)
	})
}

func loadJobsCmd(r runnerClient, scopeDir string) tea.Cmd {
	return func() tea.Msg {
		jobs, err := r.list(scopeDir)
		return listMsg{jobs: jobs, err: err}
	}
}

// logTailCapBytes bounds how much of each log the TUI loads per refresh.
// Logs are re-read every tick while a run is selected; reading a runaway
// multi-GB log in full would stall the UI and balloon memory.
const logTailCapBytes = 2 << 20

// readLogTail returns up to the last logTailCapBytes of the file. When the
// file is larger, the partial first line is dropped and a truncation banner
// is prepended so the user knows they're looking at a tail.
func readLogTail(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return "", err
	}
	size := st.Size()
	if size > logTailCapBytes {
		if _, err := f.Seek(size-logTailCapBytes, io.SeekStart); err != nil {
			return "", err
		}
	}
	data, err := io.ReadAll(io.LimitReader(f, min(size, logTailCapBytes)))
	if err != nil {
		return "", err
	}
	if size > logTailCapBytes {
		if i := bytes.IndexByte(data, '\n'); i >= 0 && i+1 < len(data) {
			data = data[i+1:]
		}
		return fmt.Sprintf("[showing last %d KB of %d KB]\n%s", len(data)/1024, size/1024, data), nil
	}
	return string(data), nil
}

func loadLogsCmd(runID, runRoot string) tea.Cmd {
	return func() tea.Msg {
		if runRoot == "" {
			return logsMsg{runID: runID}
		}
		stdoutPath := filepath.Join(runRoot, "stdout.log")
		stderrPath := filepath.Join(runRoot, "stderr.log")

		stdout, err := readLogTail(stdoutPath)
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return logsMsg{runID: runID, err: err}
		}
		stderr, err := readLogTail(stderrPath)
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return logsMsg{runID: runID, err: err}
		}

		return logsMsg{
			runID:  runID,
			stdout: stdout,
			stderr: stderr,
		}
	}
}

func actionCmd(r runnerClient, scopeDir string, action appAction, selected *runSummary, values map[string]string) tea.Cmd {
	return func() tea.Msg {
		raw, runID, statusMsg, filter, err := r.runAction(scopeDir, action, selected, values)
		return actionMsg{
			waitAfterStart: action.Command == "start" && values["blocking"] == "true",
			waitCtx:        r.waitCtx, selected: selected,
			name:       action.Name,
			raw:        raw,
			runID:      runID,
			statusMsg:  statusMsg,
			filter:     filter,
			filterName: action.Name,
			err:        err,
		}
	}
}

func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	var cmds []tea.Cmd

	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width = msg.Width
		m.height = msg.Height
		m.layout()
		m.refreshViewports()
	case tickMsg:
		cmds = append(cmds, tickCmd())
		if !m.listInFlight {
			m.listInFlight = true
			cmds = append(cmds, loadJobsCmd(m.runner, m.scopeDir))
		}
		if job := m.selectedJob(); job != nil {
			if m.inputVisible {
				m.loadInputContent()
				m.refreshLogViewports()
			}
			cmds = append(cmds, loadLogsCmd(job.RunID, job.RunRoot))
		}
	case listMsg:
		m.listInFlight = false
		if msg.err != nil {
			m.statusErr = true
			m.statusText = msg.err.Error()
			break
		}
		if m.statusText == "Loading runner jobs…" {
			m.statusText = fmt.Sprintf("Loaded %d runner jobs.", len(msg.jobs))
			m.statusErr = false
		}
		previous := m.selectedJob()
		m.jobs = sortJobs(msg.jobs)
		m.reconcileSelection()
		if m.filterActive && !sameOutput(previous, m.selectedJob()) {
			m.clearFilter()
		}
		if m.autoMode && m.selectNewActiveRun() {
			m.clearFilter()
			m.stdoutFollow = true
			m.stderrFollow = true
			m.statusText = fmt.Sprintf("Auto-mode selected new active run: %s", m.selectedJobName())
			m.statusErr = false
		}
		m.rememberRunIDs()
		m.refreshJobsViewport(false)
		if job := m.selectedJob(); job != nil {
			m.loadInputContent()
			cmds = append(cmds, loadLogsCmd(job.RunID, job.RunRoot))
		} else {
			m.stdoutContent = ""
			m.stderrContent = ""
			m.inputContent = ""
			m.refreshViewports()
		}
	case logsMsg:
		if msg.err != nil {
			m.statusErr = true
			m.statusText = msg.err.Error()
			break
		}
		job := m.selectedJob()
		if job == nil || job.RunID != msg.runID {
			break
		}
		m.fullStdout = strings.TrimRight(msg.stdout, "\n")
		m.fullStderr = strings.TrimRight(msg.stderr, "\n")
		if !m.filterActive {
			m.stdoutContent = m.fullStdout
			m.stderrContent = m.fullStderr
		}
		m.refreshLogViewports()
	case actionMsg:
		if msg.waitCtx != nil && msg.waitCtx.Err() != nil {
			break
		}
		if msg.waitAfterStart && msg.err == nil && msg.runID != "" {
			m.selectedID = msg.runID
			client := m.runner
			client.waitCtx, m.cancelWait = context.WithCancel(context.Background())
			wait := appAction{Command: "status", Name: msg.name, NeedsSelection: true}
			return m, actionCmd(client, m.scopeDir, wait, &runSummary{RunID: msg.runID}, map[string]string{"wait": "true"})
		}
		if m.cancelWait != nil {
			m.cancelWait()
			m.cancelWait = nil
		}
		m.busy = false
		m.busyAction = ""
		m.statusErr = msg.err != nil
		if msg.err != nil {
			m.statusText = msg.err.Error()
		} else if msg.statusMsg != "" {
			m.statusText = msg.statusMsg
		} else {
			m.statusText = fmt.Sprintf("%s completed", msg.name)
		}
		if msg.filter != nil {
			if !sameOutput(msg.selected, m.selectedJob()) {
				m.statusText = "Selection or turn changed. Run grep again."
				break
			}
			m.applyGrepFilter(*msg.filter)
		} else if msg.raw != "" {
			m.modalOpen = true
			m.modalTitle = msg.name
			m.setModalContent(msg.raw)
			m.focus = focusModal
		}
		if msg.runID != "" {
			m.selectedID = msg.runID
		}
		m.cancelCommand()
		if !m.listInFlight {
			m.listInFlight = true
			cmds = append(cmds, loadJobsCmd(m.runner, m.scopeDir))
		}
	case tea.MouseMsg:
		return m.handleMouse(msg)
	case tea.KeyMsg:
		return m.handleKey(msg)
	}

	return m, tea.Batch(cmds...)
}
