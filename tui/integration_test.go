package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
)

// Invoke every action through the real Go -> Python boundary, always inside
// an isolated project. RUNNER_TEST_ROOT also exercises the staged install.
func TestRunnerClientIntegration(t *testing.T) {
	t.Run("local", func(t *testing.T) { testRunnerClient(t, false) })
	t.Run("remote", func(t *testing.T) { testRunnerClient(t, true) })
}

func testRunnerClient(t *testing.T, remote bool) {
	if runtime.GOOS == "windows" {
		t.Setenv("RUNNER_SHELL", "cmd")
	}
	root := os.Getenv("RUNNER_TEST_ROOT")
	if root == "" {
		root = ".."
	}
	core, err := filepath.Abs(filepath.Join(root, "core", "runner_core.py"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	t.Chdir(dir)
	if err := os.Mkdir(".git", 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("XDG_STATE_HOME", dir)
	r := runnerClient{corePath: core}
	actions := map[string]appAction{}
	for _, a := range buildActions() {
		actions[a.Command] = a
	}
	if len(actions) != 7 {
		t.Fatalf("check coverage of %d actions", len(actions))
	}
	var job runSummary
	do := func(name string, args map[string]string) (string, *grepFilter) {
		t.Helper()
		raw, id, _, filter, err := r.runAction(dir, actions[name], &job, args)
		if err != nil {
			t.Fatal(name, err)
		}
		if id != "" {
			if job.RunID != "" && id != job.RunID {
				t.Fatal("run identity changed")
			}
			job.RunID = id
		}
		return raw, filter
	}
	script := `import sys, time
print('::run:: {"v":"event","msg":"fresh"}')
print('READY http://localhost:8123', flush=True)
print('--flag warning', file=sys.stderr, flush=True)
time.sleep(60)
`
	executionDir := dir
	if remote {
		executionDir = filepath.Join(dir, "other", "app")
		if err := os.MkdirAll(executionDir, 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.Mkdir(filepath.Join(dir, "other", ".git"), 0700); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(executionDir, "job.py"), []byte(script), 0600); err != nil {
		t.Fatal(err)
	}
	py := append([]string{}, pythonCommand(core)...)
	py[0] = `"` + py[0] + `"`
	command := strings.Join(py, " ") + " job.py"
	if remote {
		raw, err := r.execJSON("start", "--cmd", command, "--cwd", executionDir, "--name", "fixture", "--description", "TUI integration", "--no-blocking")
		if err != nil || json.Unmarshal(raw, &job) != nil || !job.RemoteSession || job.Cwd == "" {
			t.Fatal(err, string(raw))
		}
	} else {
		m := newModel(dir, core)
		m.width, m.height = 120, 36
		m.layout()
		rejected := actionCmd(r, dir, actions["start"], nil, map[string]string{"cmd": "echo one | head"})()
		next, _ := m.Update(rejected)
		if result := next.(model); !result.modalOpen || !result.statusErr || !strings.Contains(rejected.(actionMsg).raw, "bypassSanityFilter") {
			t.Fatal("missing sanity filter details", rejected)
		}
		m.busy = true
		start := actionCmd(r, dir, actions["start"], nil, map[string]string{
			"cmd": command, "name": "fixture", "description": "TUI integration", "blocking": "true",
		})()
		job.RunID = start.(actionMsg).runID
		next, wait := m.Update(start)
		m = next.(model)
		if job.RunID == "" || wait == nil || m.cancelWait == nil || m.selectedID != job.RunID {
			t.Fatal("blocking start did not transition to a cancellable wait", start)
		}
		done := make(chan tea.Msg, 1)
		go func() { done <- wait() }()
		next, _ = m.handleKey(tea.KeyMsg{Type: tea.KeyEsc})
		select {
		case reply := <-done:
			after, _ := next.(model).Update(reply)
			if after.(model).busy || after.(model).modalOpen {
				t.Fatal("cancelled wait still active")
			}
		case <-time.After(5 * time.Second):
			t.Fatal("Esc did not release status")
		}
	}
	defer func() {
		if job.RunID != "" {
			_, _, _, _, _ = r.runAction(dir, actions["kill"], &job, nil)
		}
	}()
	raw, _ := do("wait-for", map[string]string{"pattern": "warning", "stream": "stderr"})
	if !strings.Contains(raw, "matched") {
		t.Fatal(raw)
	}
	jobs, err := r.list(dir)
	if err != nil || len(jobs) != 1 {
		t.Fatal(jobs, err)
	}
	oldID := job.RunID
	job = jobs[0]
	if job.RemoteSession != remote || job.RunID != oldID || job.State != "running" || job.Description != "TUI integration" || len(job.Endpoints) == 0 || readInputContent(job.RunRoot) != command {
		t.Fatalf("bad list: %+v", job)
	}
	logs := loadLogsCmd(job.RunID, job.RunRoot)().(logsMsg)
	if !strings.Contains(logs.stdout, "READY") || !strings.Contains(logs.stderr, "warning") {
		t.Fatal(logs)
	}
	_, filter := do("grep", map[string]string{"pattern": "ready|warning", "ignoreCase": "true", "before": "1"})
	if filter.stdoutMatches != 1 || filter.stderrMatches != 1 || !strings.Contains(filter.stdout, "fresh") {
		t.Fatal(filter)
	}
	_, filter = do("grep", map[string]string{"pattern": "--flag"})
	if filter.stderrMatches != 1 {
		t.Fatal("missing leading-dash match")
	}
	raw, _ = do("status", map[string]string{"grep": "warning"})
	if !strings.Contains(raw, "warning") {
		t.Fatal(raw)
	}
	// The default MCP reader still receives the event after human inspection.
	b, err := r.execJSON("status", "--run-id", job.RunID, "--no-wait")
	var s struct{ Delta struct{ NewEventCount int } }
	if err != nil || json.Unmarshal(b, &s) != nil || s.Delta.NewEventCount != 1 {
		t.Fatal(err, string(b))
	}
	raw, _ = do("restart", nil)
	if !strings.Contains(raw, "killedPreviousPid") {
		t.Fatal(raw)
	}
	do("wait-for", map[string]string{"pattern": "READY"})
	jobs, err = r.list(dir)
	if err != nil || len(jobs) != 1 || jobs[0].RestartCount != 1 || jobs[0].PID == job.PID {
		t.Fatal(jobs, err)
	}
	do("kill", nil)
	_, _, msg, _, err := r.runAction(dir, actions["kill"], &job, nil)
	if err != nil || !strings.Contains(msg, "No process stopped") {
		t.Fatal(msg, err)
	}
	do("purge", map[string]string{"mode": "run-id", "value": job.RunID})
	if _, err := os.Stat(job.RunRoot); !os.IsNotExist(err) {
		t.Fatal("purge left the run directory")
	}
	job.RunID = ""
	if jobs, err := r.list(dir); err != nil || len(jobs) != 0 {
		t.Fatal(jobs, err)
	}
}

func TestAgentActionsAndInput(t *testing.T) {
	job := &runSummary{RunID: "example", Agent: runAgent{Runtime: "copilot", Turn: 2}}
	if _, _, err := buildActionArgs(".", appAction{Command: "restart"}, job, nil); err == nil {
		t.Fatal("agent restart offered")
	}
	args, _, err := buildActionArgs(".", appAction{Command: "grep"}, job, map[string]string{"allTurns": "true", "pattern": "reply"})
	if err != nil || !strings.Contains(strings.Join(args, " "), "--all-turns") {
		t.Fatal(args, err)
	}
	if _, err := parseGrepFilter([]byte(`{"error":"invalid regex"}`)); err == nil {
		t.Fatal("invalid grep suppressed")
	}
	m := newModel(".", "")
	m.beginCommand(m.actions[0])
	for _, ch := range "jk" {
		updated, _ := m.handleCommandKey(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{ch}})
		m = updated.(model)
	}
	if m.commandValues()["pattern"] != "jk" {
		t.Fatal("navigation keys consumed form text")
	}
}

func TestWaitCancelAndKill(t *testing.T) {
	m := newModel(".", "")
	m.jobs = []runSummary{{RunID: "example", State: "running"}}
	m.selectedIdx = 0
	for i, a := range m.actions {
		if a.Command == "wait-for" {
			m.actionIdx = i
		}
	}
	m.openAction()
	m.fields[0].input.SetValue("ready")
	m.submitAction()
	if m.cancelWait == nil {
		t.Fatal("no wait handle")
	}
	updated, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyEsc})
	m = updated.(model)
	if m.busy || m.cancelWait != nil {
		t.Fatal("Esc did not release wait")
	}
	m.openAction()
	m.fields[0].input.SetValue("ready")
	m.submitAction()
	for i, a := range m.actions {
		if a.Command == "kill" {
			m.actionIdx = i
		}
	}
	cmd := m.openAction()
	if cmd == nil || m.busyAction != "kill" || m.cancelWait != nil {
		t.Fatal("Kill is blocked by a pending wait")
	}
}

func TestGrepExpiresOnTurnOrRestart(t *testing.T) {
	a := runSummary{RunID: "example", Agent: runAgent{Runtime: "claude", Turn: 1}}
	b := a
	if !sameOutput(&a, &b) {
		t.Fatal("stable output must retain its filter")
	}
	b.Agent.Turn++
	if sameOutput(&a, &b) {
		t.Fatal("filter followed the wrong turn")
	}
	b = a
	b.RestartCount++
	if sameOutput(&a, &b) {
		t.Fatal("filter survived restart")
	}
}

func TestPurgePartialReportOpensModal(t *testing.T) {
	root := t.TempDir()
	fixture := filepath.Join(root, "fixture.py")
	if err := os.WriteFile(fixture, []byte("import sys\nprint('{\"purged\":[{}],\"errors\":[{\"error\":\"locked\"}]}')\nsys.exit(1)\n"), 0600); err != nil {
		t.Fatal(err)
	}
	m := newModel(root, fixture)
	m.width, m.height = 120, 36
	m.layout()
	msg := actionCmd(m.runner, root, appAction{Command: "purge", Name: "purge"}, nil, nil)()
	next, _ := m.Update(msg)
	result := next.(model)
	if !result.statusErr || !result.modalOpen || !strings.Contains(result.modalVP.View(), "locked") {
		t.Fatal("missing purge error details", result.statusText)
	}
}

func TestResultWindowBlocksUnderlyingAction(t *testing.T) {
	m := newModel(".", "")
	m.modalOpen = true
	m.jobs = []runSummary{{RunID: "job", State: "running"}}
	m.selectedIdx = 0
	for i, action := range m.actions {
		if action.Command == "restart" {
			m.actionIdx = i
		}
	}
	next, cmd := m.handleKey(tea.KeyMsg{Type: tea.KeyEnter})
	if cmd != nil || next.(model).busy || !next.(model).modalOpen {
		t.Fatal("Enter on a result should not repeat a restart")
	}
}

func TestLogTailWithOneLongLine(t *testing.T) {
	path := filepath.Join(t.TempDir(), "stdout.log")
	if err := os.WriteFile(path, []byte(strings.Repeat("x", logTailCapBytes)+"finish\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if tail, err := readLogTail(path); err != nil || !strings.HasSuffix(tail, "finish\n") {
		t.Fatal("lost the only line", err)
	}
}

func TestJobRowStaysOnOneLine(t *testing.T) {
	m := newModel(".", "")
	m.jobsVP.Width = 30
	row := m.renderJobLine(0, runSummary{Name: "build\n\x1b[31m測試測試測試測試測試測試測試測試測試", State: "running"})
	if strings.ContainsAny(row, "\r\n") || !strings.Contains(row, "build") {
		t.Fatalf("invalid row %q", row)
	}
}
