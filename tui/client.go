package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"os/user"
	"path/filepath"
	"strings"
)

func (r runnerClient) list(scopeDir string) ([]runSummary, error) {
	stdout, err := r.execJSON("list", "--cwd", scopeDir)
	if err != nil {
		return nil, err
	}
	var jobs []runSummary
	if err := json.Unmarshal(stdout, &jobs); err != nil {
		return nil, fmt.Errorf("failed to parse runner list: %w", err)
	}
	return jobs, nil
}

func (r runnerClient) runAction(scopeDir string, action appAction, selected *runSummary, values map[string]string) (string, string, string, *grepFilter, error) {
	args, statusMsg, err := buildActionArgs(scopeDir, action, selected, values)
	if err != nil {
		return "", "", "", nil, err
	}
	stdout, err := r.execJSON(args...)
	if err != nil {
		// Purge reports partial success on stdout even when a deletion fails.
		if action.Command == "purge" && json.Valid(stdout) {
			return prettyJSON(stdout), "", "", nil, fmt.Errorf("Purge incomplete. See errors in the report.")
		}
		if json.Valid(stdout) {
			return prettyJSON(stdout), "", "", nil, err
		}
		return "", "", "", nil, err
	}
	runID := extractRunID(stdout)
	if action.Command == "kill" {
		var result struct {
			Killed bool
			Reason string
		}
		if err := json.Unmarshal(stdout, &result); err != nil {
			return "", "", "", nil, err
		}
		if !result.Killed {
			statusMsg = "No process stopped: " + result.Reason
		}
	}
	if action.Command == "grep" {
		filter, err := parseGrepFilter(stdout)
		if err != nil {
			return "", "", "", nil, err
		}
		return "", runID, statusMsg, filter, nil
	}
	return prettyJSON(stdout), runID, statusMsg, nil, nil
}

func buildActionArgs(scopeDir string, action appAction, selected *runSummary, values map[string]string) ([]string, string, error) {
	if action.NeedsSelection && selected == nil {
		return nil, "", fmt.Errorf("%s needs a selected run", action.Name)
	}
	// Only actions on a specific run follow its execution directory.
	// Start and bulk purge belong to the project opened in this TUI.
	if selected != nil && selected.RemoteSession && selected.Cwd != "" {
		byID := action.Command == "purge" && values["mode"] == "run-id" && values["value"] == selected.RunID
		if action.NeedsSelection || byID {
			scopeDir = selected.Cwd
		}
	}
	switch action.Command {
	case "grep":
		args := []string{"grep", "--run-id", selected.RunID, "--pattern=" + values["pattern"], "--stream", valueOr(values, "stream", "both"), "--cwd", scopeDir, "--pretty"}
		if values["before"] != "" {
			args = append(args, "--B", values["before"])
		}
		if values["after"] != "" {
			args = append(args, "--A", values["after"])
		}
		if values["limit"] != "" {
			args = append(args, "--limit", values["limit"])
		}
		if values["ignoreCase"] == "true" {
			args = append(args, "--ignore-case")
		}
		if values["allTurns"] == "true" {
			args = append(args, "--all-turns")
		}
		return args, "grep completed.", nil
	case "status":
		args := []string{"status", "--run-id", selected.RunID, "--cwd", scopeDir, "--no-wait", "--pretty"}
		if values["wait"] == "true" {
			args = []string{"status", "--run-id", selected.RunID, "--cwd", scopeDir, "--wait", "--pretty"}
		}
		// A human inspection must not consume the MCP default reader's events.
		args = append(args, "--agent", prefix+"-cli")
		if values["grep"] != "" {
			args = append(args, "--grep="+values["grep"], "--grep-stream", valueOr(values, "grepStream", "both"))
		}
		return args, "status refreshed.", nil
	case "wait-for":
		args := []string{"wait-for", "--run-id", selected.RunID, "--pattern=" + values["pattern"], "--stream", valueOr(values, "stream", "both"), "--cwd", scopeDir, "--pretty"}
		if values["ignoreCase"] == "true" {
			args = append(args, "--ignore-case")
		}
		return args, "wait-for finished.", nil
	case "start":
		args := []string{"start", "--cmd=" + values["cmd"], "--pretty"}
		if host := values["remoteHost"]; host != "" {
			args = append(args, "--remote-host="+host)
			if path := values["remoteCwd"]; path != "" {
				args = append(args, "--cwd="+path)
			}
		} else if values["remoteCwd"] != "" {
			return nil, "", fmt.Errorf("SSH directory requires a host")
		} else {
			args = append(args, "--cwd", scopeDir)
		}
		if values["bypassSanityFilter"] == "true" {
			args = append(args, "--bypass-sanity-filter")
		}
		// Wait only after the start has returned an ID. Esc can then
		// cancel the status request without interrupting dispatch.
		args = append(args, "--no-blocking")
		if values["name"] != "" {
			args = append(args, "--name="+values["name"])
		}
		if values["description"] != "" {
			args = append(args, "--description="+values["description"])
		}
		return args, fmt.Sprintf("started %q", values["cmd"]), nil
	case "restart":
		if selected.Agent.Runtime != "" {
			return nil, "", fmt.Errorf("Continue %s with runId and ask in the agent tool. Restart is for commands.", selected.Agent.Runtime)
		}
		return []string{"restart", "--run-id", selected.RunID, "--cwd", scopeDir}, "selected run restarted.", nil
	case "kill":
		return []string{"kill", "--run-id", selected.RunID, "--cwd", scopeDir}, "selected run killed.", nil
	case "purge":
		args := []string{"purge", "--cwd", scopeDir, "--pretty"}
		switch values["mode"] {
		case "", "terminal":
		case "success", "failed":
			args = append(args, "--result", values["mode"])
		case "older-than":
			if values["value"] == "" {
				return nil, "", fmt.Errorf("purge older-than needs a seconds value")
			}
			args = append(args, "--older-than", values["value"])
		case "run-id":
			if values["value"] == "" {
				return nil, "", fmt.Errorf("purge run-id needs a runId value")
			}
			args = append(args, "--run-id", values["value"])
		default:
			return nil, "", fmt.Errorf("unknown purge mode %q", values["mode"])
		}
		return args, "purge finished.", nil
	default:
		return nil, "", fmt.Errorf("unsupported action: %s", action.Command)
	}
}

func valueOr(values map[string]string, key, fallback string) string {
	if values[key] == "" {
		return fallback
	}
	return values[key]
}

func parseGrepFilter(raw []byte) (*grepFilter, error) {
	var response grepResponse
	if err := json.Unmarshal(raw, &response); err != nil {
		return nil, fmt.Errorf("failed to parse grep response: %w", err)
	}
	if response.Error != "" {
		return nil, fmt.Errorf("grep: %s", response.Error)
	}
	stdoutLines := []string{}
	stderrLines := []string{}
	stdoutMatches := 0
	stderrMatches := 0

	for _, match := range response.Matches {
		rendered := renderGrepMatch(match)
		switch match.Stream {
		case "stdout":
			stdoutLines = append(stdoutLines, rendered...)
			stdoutMatches++
		case "stderr":
			stderrLines = append(stderrLines, rendered...)
			stderrMatches++
		}
	}

	if len(stdoutLines) == 0 {
		stdoutLines = append(stdoutLines, fmt.Sprintf("No stdout matches for %q.", response.Pattern))
	}
	if len(stderrLines) == 0 {
		stderrLines = append(stderrLines, fmt.Sprintf("No stderr matches for %q.", response.Pattern))
	}

	return &grepFilter{
		pattern:       response.Pattern,
		stdout:        strings.Join(stdoutLines, "\n"),
		stderr:        strings.Join(stderrLines, "\n"),
		totalMatches:  response.TotalMatches,
		stdoutMatches: stdoutMatches,
		stderrMatches: stderrMatches,
		truncated:     response.Truncated,
	}, nil
}

func renderGrepMatch(match grepMatch) []string {
	lines := []string{}
	if match.Turn > 0 {
		lines = append(lines, fmt.Sprintf("Turn %d", match.Turn))
	}
	for i, line := range match.Context.Before {
		lineNo := match.LineNo - len(match.Context.Before) + i
		if lineNo < 1 {
			lineNo = 1
		}
		lines = append(lines, fmt.Sprintf("%6d- %s", lineNo, line))
	}
	lines = append(lines, fmt.Sprintf("%6d: %s", match.LineNo, match.Line))
	for i, line := range match.Context.After {
		lines = append(lines, fmt.Sprintf("%6d- %s", match.LineNo+i+1, line))
	}
	lines = append(lines, "")
	return lines
}

func (r runnerClient) execJSON(args ...string) ([]byte, error) {
	cmd := coreCommand(r.waitCtx, r.corePath, args...)
	var stdout bytes.Buffer
	var stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		report := stdout.Bytes()
		if !json.Valid(report) && json.Valid(stderr.Bytes()) {
			report = stderr.Bytes()
		}
		var detail struct{ Error string }
		_ = json.Unmarshal(report, &detail)
		msg := detail.Error
		if msg == "" {
			msg = strings.TrimSpace(stderr.String())
		}
		if msg == "" {
			msg = strings.TrimSpace(stdout.String())
		}
		if msg == "" {
			msg = err.Error()
		}
		return report, fmt.Errorf("%s", msg)
	}
	return stdout.Bytes(), nil
}

// The installer gives the public executable its instance name. On Unix
// the symlink resolves to the private payload. Windows copies the executable.
var prefix = cliPrefix(os.Args[0])

func cliPrefix(path string) string {
	name := strings.TrimSuffix(filepath.Base(path), ".exe")
	if head, ok := strings.CutSuffix(name, "-cli"); ok && head != "" {
		return head
	}
	return "runner"
}

func findCorePath() (string, error) {
	if env := os.Getenv("RUNNER_CORE"); env != "" {
		if fileExists(env) {
			return env, nil
		}
	}

	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil {
		exe = resolved
	}
	exeDir := filepath.Dir(exe)
	usr, _ := user.Current()
	home := ""
	if usr != nil {
		home = usr.HomeDir
	}

	// XDG data dir (honors $XDG_DATA_HOME), where the installer places the
	// payload: <dataHome>/runner-mcp/core/runner_core.py
	dataHome := dataHome(home)

	candidates := []string{
		filepath.Clean(filepath.Join(exeDir, "..", "core", "runner_core.py")),
		filepath.Clean(filepath.Join(exeDir, "..", "..", "core", "runner_core.py")),
	}
	if dataHome != "" {
		candidates = append(candidates, filepath.Join(dataHome, prefix+"-mcp", "core", "runner_core.py"))
	}
	for _, candidate := range candidates {
		if fileExists(candidate) {
			return candidate, nil
		}
	}
	return "", fmt.Errorf("runner_core.py not found; checked %s", strings.Join(candidates, ", "))
}

func fileExists(path string) bool {
	info, err := os.Stat(path)
	return err == nil && !info.IsDir()
}

func extractRunID(raw []byte) string {
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		return ""
	}
	if runID, ok := payload["runId"].(string); ok {
		return runID
	}
	return ""
}

func prettyJSON(raw []byte) string {
	var out bytes.Buffer
	if err := json.Indent(&out, raw, "", "  "); err == nil {
		return out.String()
	}
	return strings.TrimSpace(string(raw))
}
