package main

import (
	"encoding/json"
	tea "github.com/charmbracelet/bubbletea"
	"os"
	"path/filepath"
	"strings"
)

func (m *model) scrollFocused(delta, x, y int) {
	if m.modalOpen {
		if delta < 0 {
			m.modalVP.LineUp(-delta)
		} else {
			m.modalVP.LineDown(delta)
		}
		return
	}
	switch {
	case m.jobsRect.contains(x, y):
		if delta < 0 {
			m.jobsVP.LineUp(-delta)
			m.jobsPinnedBottom = false
		} else {
			m.jobsVP.LineDown(delta)
			m.jobsPinnedBottom = m.isViewportNearBottom(m.jobsVP)
		}
		m.focus = focusJobs
	case m.inputRect.contains(x, y):
		if delta < 0 {
			m.inputVP.LineUp(-delta)
		} else {
			m.inputVP.LineDown(delta)
		}
		m.focus = focusInput
	case m.stdoutRect.contains(x, y):
		if delta < 0 {
			m.stdoutVP.LineUp(-delta)
		} else {
			m.stdoutVP.LineDown(delta)
		}
		m.stdoutFollow = m.isViewportNearBottom(m.stdoutVP)
		m.focus = focusStdout
	case m.stderrRect.contains(x, y):
		if delta < 0 {
			m.stderrVP.LineUp(-delta)
		} else {
			m.stderrVP.LineDown(delta)
		}
		m.stderrFollow = m.isViewportNearBottom(m.stderrVP)
		m.focus = focusStderr
	}
}

func (m *model) reloadSelectedLogs() tea.Cmd {
	job := m.selectedJob()
	if job == nil {
		m.inputContent = ""
		return nil
	}
	m.loadInputContent()
	m.refreshLogViewports()
	return loadLogsCmd(job.RunID, job.RunRoot)
}

// loadInputContent populates m.inputContent with the original command or
// prompt for the selected run, read directly from the run dir (same pattern
// loadLogsCmd uses to read stdout.log/stderr.log from RunRoot). For a normal
// run this is meta.json's "cmd". For a sub-agent run (meta has agentRuntime)
// it's the current turn's prompt.md, falling back to meta cmd when prompt.md
// is absent. This is a cheap synchronous read of a few hundred bytes, so it
// runs inline on selection rather than through a tea.Cmd.
func (m *model) loadInputContent() {
	job := m.selectedJob()
	if job == nil {
		m.inputContent = ""
		return
	}
	m.inputContent = readInputContent(job.RunRoot)
}

func readInputContent(runRoot string) string {
	if runRoot == "" {
		return ""
	}
	meta := readRunMeta(runRoot)
	if meta != nil && meta.AgentRuntime != "" {
		promptPath := filepath.Join(runRoot, "prompt.md")
		if data, err := os.ReadFile(promptPath); err == nil {
			if text := strings.TrimRight(string(data), "\n"); text != "" {
				return text
			}
		}
	}
	if meta != nil && meta.Cmd != "" {
		return meta.Cmd
	}
	return ""
}

func readRunMeta(runRoot string) *runMeta {
	data, err := os.ReadFile(filepath.Join(runRoot, "meta.json"))
	if err != nil {
		return nil
	}
	var meta runMeta
	if err := json.Unmarshal(data, &meta); err != nil {
		return nil
	}
	return &meta
}

func sameOutput(a, b *runSummary) bool {
	return a != nil && b != nil && a.RunID == b.RunID && a.RestartCount == b.RestartCount && a.Agent.Turn == b.Agent.Turn
}

func (m *model) selectedJob() *runSummary {
	if m.selectedIdx < 0 || m.selectedIdx >= len(m.jobs) {
		return nil
	}
	return &m.jobs[m.selectedIdx]
}

func (m *model) reconcileSelection() {
	if len(m.jobs) == 0 {
		m.selectedIdx = -1
		m.selectedID = ""
		return
	}
	if m.selectedID != "" {
		for i := range m.jobs {
			if m.jobs[i].RunID == m.selectedID {
				m.selectedIdx = i
				return
			}
		}
	}
	if m.selectedIdx < 0 || m.selectedIdx >= len(m.jobs) {
		m.selectedIdx = len(m.jobs) - 1
	}
	m.selectedID = m.jobs[m.selectedIdx].RunID
}

func (m *model) selectNewActiveRun() bool {
	if !m.runIDsReady || len(m.jobs) == 0 {
		return false
	}

	newestIdx := -1
	for i, job := range m.jobs {
		if !isActiveRun(job) {
			continue
		}
		if _, seen := m.knownRunIDs[job.RunID]; seen {
			continue
		}
		if newestIdx == -1 || job.StartedAt > m.jobs[newestIdx].StartedAt {
			newestIdx = i
		}
	}
	if newestIdx == -1 {
		return false
	}

	m.selectedIdx = newestIdx
	m.selectedID = m.jobs[newestIdx].RunID
	return true
}

func (m *model) rememberRunIDs() {
	if m.knownRunIDs == nil {
		m.knownRunIDs = make(map[string]struct{}, len(m.jobs))
	}
	for _, job := range m.jobs {
		m.knownRunIDs[job.RunID] = struct{}{}
	}
	m.runIDsReady = true
}

func (m model) selectedJobName() string {
	job := m.selectedJob()
	if job == nil {
		return ""
	}
	return job.Name
}

func isActiveRun(job runSummary) bool {
	return job.State != "exited" && job.State != "unavailable"
}
