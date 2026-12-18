package main

import (
	"context"
	"fmt"
	"github.com/charmbracelet/bubbles/textinput"
	tea "github.com/charmbracelet/bubbletea"
	"strings"
)

// Only read-only waits may be cancelled. The command itself belongs to
// its detached supervisor, and mutating actions must finish dispatching.
func (m *model) stopWaiting() {
	m.cancelWait()
	m.cancelWait = nil
	m.busy = false
	m.busyAction = ""
	m.statusText = "Stopped waiting. The run was left alone."
}

func (m *model) openAction() tea.Cmd {
	action := m.actions[m.actionIdx]
	if m.busy {
		if m.cancelWait == nil || action.Command != "kill" {
			return nil
		}
		m.stopWaiting()
	}
	selected := m.selectedJob()

	if action.NeedsSelection && selected == nil {
		m.statusErr = true
		m.statusText = fmt.Sprintf("%s needs a selected run.", action.Name)
		return nil
	}
	m.beginCommand(action)
	if len(m.fields) == 0 {
		return m.submitAction()
	}
	m.statusErr = false
	m.statusText = fmt.Sprintf("Editing %s. Tab changes fields, Enter submits, Esc cancels.", action.Name)
	return nil
}

func (m *model) submitAction() tea.Cmd {
	action := m.actions[m.actionIdx]
	selected := m.selectedJob()
	values := m.commandValues()
	for _, field := range m.fields {
		if field.spec.Required && strings.TrimSpace(values[field.spec.Name]) == "" {
			m.statusErr = true
			m.statusText = fmt.Sprintf("%s is required.", field.spec.Label)
			return nil
		}
	}

	m.busy = true
	m.busyAction = action.Name
	m.statusErr = false
	m.statusText = fmt.Sprintf("Running %s…", action.Name)
	m.commandMode = false
	client := m.runner
	if action.Command == "wait-for" || action.Command == "status" {
		client.waitCtx, m.cancelWait = context.WithCancel(context.Background())
	}
	return actionCmd(client, m.scopeDir, action, selected, values)
}

func (m *model) beginCommand(action appAction) {
	m.commandMode = true
	m.focus = focusPrompt
	m.fieldIdx = 0
	m.fields = make([]commandField, 0, len(action.Fields))
	for _, spec := range action.Fields {
		field := commandField{spec: spec}
		if spec.Kind == fieldText {
			input := textinput.New()
			input.Prompt = ""
			input.CharLimit = 0
			input.Placeholder = spec.Placeholder
			input.SetValue(spec.Default)
			field.input = input
		}
		if spec.Kind == fieldEnum {
			for i, option := range spec.Options {
				if option == spec.Default {
					field.enumIndex = i
					break
				}
			}
		}
		m.fields = append(m.fields, field)
	}
	m.focusActiveField()
}

func (m *model) cancelCommand() {
	m.commandMode = false
	m.fields = nil
	m.fieldIdx = 0
	m.prompt.SetValue("")
	m.syncPromptMeta()
}

func (m *model) applyGrepFilter(filter grepFilter) {
	m.filterActive = true
	m.filterTitle = fmt.Sprintf("grep %q", filter.pattern)
	m.stdoutContent = filter.stdout
	m.stderrContent = filter.stderr
	m.stdoutFollow = false
	m.stderrFollow = false
	m.stdoutVP.GotoTop()
	m.stderrVP.GotoTop()
	truncated := ""
	if filter.truncated {
		truncated = " truncated"
	}
	m.statusErr = false
	m.statusText = fmt.Sprintf("Grep matched %d lines (%d stdout, %d stderr)%s. Esc restores full logs.", filter.totalMatches, filter.stdoutMatches, filter.stderrMatches, truncated)
	m.refreshLogViewports()
}

func (m *model) clearFilter() {
	if !m.filterActive {
		return
	}
	m.filterActive = false
	m.filterTitle = ""
	m.stdoutContent = m.fullStdout
	m.stderrContent = m.fullStderr
	m.stdoutFollow = true
	m.stderrFollow = true
	m.refreshLogViewports()
}

func (m *model) focusActiveField() {
	for i := range m.fields {
		if m.fields[i].spec.Kind == fieldText {
			if i == m.fieldIdx {
				m.fields[i].input.Focus()
			} else {
				m.fields[i].input.Blur()
			}
		}
	}
}

func (m *model) nextField() {
	if len(m.fields) == 0 {
		return
	}
	m.fieldIdx = (m.fieldIdx + 1) % len(m.fields)
	m.focusActiveField()
}

func (m *model) previousField() {
	if len(m.fields) == 0 {
		return
	}
	m.fieldIdx--
	if m.fieldIdx < 0 {
		m.fieldIdx = len(m.fields) - 1
	}
	m.focusActiveField()
}

func (m *model) adjustEnum(delta int) {
	if len(m.fields) == 0 || m.fields[m.fieldIdx].spec.Kind != fieldEnum {
		return
	}
	options := m.fields[m.fieldIdx].spec.Options
	if len(options) == 0 {
		return
	}
	idx := (m.fields[m.fieldIdx].enumIndex + delta) % len(options)
	if idx < 0 {
		idx = len(options) - 1
	}
	m.fields[m.fieldIdx].enumIndex = idx
}

func (m model) activeFieldKind() fieldKind {
	if len(m.fields) == 0 || m.fieldIdx < 0 || m.fieldIdx >= len(m.fields) {
		return fieldText
	}
	return m.fields[m.fieldIdx].spec.Kind
}

func (m model) commandValues() map[string]string {
	values := make(map[string]string, len(m.fields))
	for _, field := range m.fields {
		switch field.spec.Kind {
		case fieldText:
			values[field.spec.Name] = strings.TrimSpace(field.input.Value())
		case fieldEnum:
			if len(field.spec.Options) > 0 && field.enumIndex >= 0 && field.enumIndex < len(field.spec.Options) {
				values[field.spec.Name] = field.spec.Options[field.enumIndex]
			}
		}
	}
	return values
}
