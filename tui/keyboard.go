package main

import (
	tea "github.com/charmbracelet/bubbletea"
)

// togglePanel flips the visibility of the named main panel (Input, Stdout,
// Stderr) and relayouts. Jobs is always on and ignored. When a panel becomes
// visible its content is refreshed; when it hides, focus that pointed at it
// falls back to jobs. Unlike the stdout/stderr-only guard that kept at least
// one of those two open, all three main panels may close at once (jobs always
// remains).
func (m *model) togglePanel(name string) {
	switch name {
	case "Input":
		m.inputVisible = !m.inputVisible
		if m.inputVisible {
			m.loadInputContent()
		} else if m.focus == focusInput {
			m.focus = focusJobs
		}
	case "Stdout":
		m.stdoutVisible = !m.stdoutVisible
		if !m.stdoutVisible && m.focus == focusStdout {
			m.focus = focusJobs
		}
	case "Stderr":
		m.stderrVisible = !m.stderrVisible
		if !m.stderrVisible && m.focus == focusStderr {
			m.focus = focusJobs
		}
	default:
		return
	}
	m.layout()
	m.refreshViewports()
}

// focusChain returns the left-to-right ordered list of focusable columns,
// skipping hidden main panels. Jobs is always present at the head and prompt
// is always the tail, so left/right navigation can walk this slice.
func (m model) focusChain() []paneFocus {
	chain := []paneFocus{focusJobs}
	if m.inputVisible {
		chain = append(chain, focusInput)
	}
	if m.stdoutVisible {
		chain = append(chain, focusStdout)
	}
	if m.stderrVisible {
		chain = append(chain, focusStderr)
	}
	chain = append(chain, focusPrompt)
	return chain
}

func (m model) focusLeftOf(cur paneFocus) paneFocus {
	chain := m.focusChain()
	for i, f := range chain {
		if f == cur {
			if i > 0 {
				return chain[i-1]
			}
			return cur
		}
	}
	return focusJobs
}

func (m model) focusRightOf(cur paneFocus) paneFocus {
	chain := m.focusChain()
	for i, f := range chain {
		if f == cur {
			if i < len(chain)-1 {
				return chain[i+1]
			}
			return cur
		}
	}
	return focusPrompt
}

func (m model) handleKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	if m.modalOpen {
		switch msg.String() {
		case "esc", "q":
			m.modalOpen = false
			m.focus = focusPrompt
			return m, nil
		case "up", "k":
			m.modalVP.LineUp(1)
			return m, nil
		case "down", "j":
			m.modalVP.LineDown(1)
			return m, nil
		case "pgup":
			m.modalVP.HalfViewUp()
			return m, nil
		case "pgdown":
			m.modalVP.HalfViewDown()
		case "ctrl+c":
			return m, tea.Quit
		}
		// Never dispatch an action through an open result window.
		return m, nil
	}
	if m.commandMode {
		return m.handleCommandKey(msg)
	}

	switch msg.String() {
	case "ctrl+c", "q":
		return m, tea.Quit
	case "1":
		m.togglePanel("Stdout")
		return m, nil
	case "2":
		m.togglePanel("Stderr")
		return m, nil
	case "3":
		m.togglePanel("Input")
		return m, nil
	case "[":
		m.outputSplit -= 0.05
		m.outputSplit = clampOutputSplit(m.outputSplit)
		m.layout()
		m.refreshViewports()
		return m, nil
	case "]":
		m.outputSplit += 0.05
		m.outputSplit = clampOutputSplit(m.outputSplit)
		m.layout()
		m.refreshViewports()
		return m, nil
	case "a":
		m.autoMode = !m.autoMode
		if m.autoMode {
			m.statusText = "Auto-mode enabled: will jump when a new active runner starts."
		} else {
			m.statusText = "Auto-mode disabled: selection stays where you put it."
		}
		m.statusErr = false
		return m, nil
	case "tab":
		m.actionIdx = (m.actionIdx + 1) % len(m.actions)
		m.syncPromptMeta()
		m.focus = focusPrompt
		return m, nil
	case "shift+tab":
		m.actionIdx--
		if m.actionIdx < 0 {
			m.actionIdx = len(m.actions) - 1
		}
		m.syncPromptMeta()
		m.focus = focusPrompt
		return m, nil
	case "enter":
		return m, m.openAction()
	case "esc":
		if m.cancelWait != nil {
			m.stopWaiting()
			return m, nil
		}
		if m.filterActive {
			m.clearFilter()
			m.statusText = "Grep results cleared."
			m.statusErr = false
		} else {
			m.cancelCommand()
			m.statusText = "Command cancelled."
			m.statusErr = false
		}
		return m, nil
	case "r":
		if m.listInFlight {
			return m, m.reloadSelectedLogs()
		}
		m.listInFlight = true
		return m, tea.Batch(loadJobsCmd(m.runner, m.scopeDir), m.reloadSelectedLogs())
	case "up", "k":
		switch m.focus {
		case focusJobs:
			if m.selectedIdx > 0 {
				m.selectedIdx--
				m.selectedID = m.jobs[m.selectedIdx].RunID
				m.clearFilter()
				m.refreshJobsViewport(true)
				m.stdoutFollow = true
				m.stderrFollow = true
				return m, m.reloadSelectedLogs()
			}
		case focusInput:
			m.inputVP.LineUp(1)
		case focusStdout:
			m.stdoutVP.LineUp(1)
			m.stdoutFollow = m.isViewportNearBottom(m.stdoutVP)
		case focusStderr:
			m.stderrVP.LineUp(1)
			m.stderrFollow = m.isViewportNearBottom(m.stderrVP)
		default:
			if len(m.jobs) > 0 {
				m.focus = focusJobs
			}
		}
		return m, nil
	case "down", "j":
		switch m.focus {
		case focusJobs:
			if m.selectedIdx >= 0 && m.selectedIdx < len(m.jobs)-1 {
				m.selectedIdx++
				m.selectedID = m.jobs[m.selectedIdx].RunID
				m.clearFilter()
				m.refreshJobsViewport(true)
				m.stdoutFollow = true
				m.stderrFollow = true
				return m, m.reloadSelectedLogs()
			}
		case focusInput:
			m.inputVP.LineDown(1)
		case focusStdout:
			m.stdoutVP.LineDown(1)
			m.stdoutFollow = m.isViewportNearBottom(m.stdoutVP)
		case focusStderr:
			m.stderrVP.LineDown(1)
			m.stderrFollow = m.isViewportNearBottom(m.stderrVP)
		}
		return m, nil
	case "left", "h":
		m.focus = m.focusLeftOf(m.focus)
		return m, nil
	case "right", "l":
		m.focus = m.focusRightOf(m.focus)
		return m, nil
	case "pgup":
		if m.focus == focusInput {
			m.inputVP.HalfViewUp()
		}
		if m.focus == focusStdout {
			m.stdoutVP.HalfViewUp()
			m.stdoutFollow = m.isViewportNearBottom(m.stdoutVP)
		}
		if m.focus == focusStderr {
			m.stderrVP.HalfViewUp()
			m.stderrFollow = m.isViewportNearBottom(m.stderrVP)
		}
		return m, nil
	case "pgdown":
		if m.focus == focusInput {
			m.inputVP.HalfViewDown()
		}
		if m.focus == focusStdout {
			m.stdoutVP.HalfViewDown()
			m.stdoutFollow = m.isViewportNearBottom(m.stdoutVP)
		}
		if m.focus == focusStderr {
			m.stderrVP.HalfViewDown()
			m.stderrFollow = m.isViewportNearBottom(m.stderrVP)
		}
		return m, nil
	}

	return m, nil
}

func (m model) handleCommandKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch msg.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "esc":
		m.cancelCommand()
		m.statusText = "Command cancelled."
		m.statusErr = false
		return m, nil
	case "tab":
		m.nextField()
		return m, nil
	case "shift+tab":
		m.previousField()
		return m, nil
	case "enter":
		if m.busy {
			return m, nil
		}
		return m, m.submitAction()
	case "up", "k":
		if m.activeFieldKind() == fieldEnum {
			m.adjustEnum(-1)
			return m, nil
		}
	case "down", "j":
		if m.activeFieldKind() == fieldEnum {
			m.adjustEnum(1)
			return m, nil
		}
	}

	if m.activeFieldKind() == fieldText {
		var cmd tea.Cmd
		m.fields[m.fieldIdx].input, cmd = m.fields[m.fieldIdx].input.Update(msg)
		return m, cmd
	}
	return m, nil
}
