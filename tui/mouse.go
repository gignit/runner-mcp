package main

import (
	"fmt"
	"github.com/atotto/clipboard"
	"github.com/charmbracelet/bubbles/viewport"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"
	"strings"
)

func (m model) handleMouse(msg tea.MouseMsg) (tea.Model, tea.Cmd) {
	switch msg.Button {
	case tea.MouseButtonWheelUp:
		m.scrollFocused(-3, msg.X, msg.Y)
		return m, nil
	case tea.MouseButtonWheelDown:
		m.scrollFocused(3, msg.X, msg.Y)
		return m, nil
	}

	switch msg.Action {
	case tea.MouseActionPress:
		if m.modalOpen {
			m.focus = focusModal
			return m, nil
		}
		if m.filterActive {
			m.clearFilter()
		}
		for _, btn := range m.headerButtons {
			if btn.rect.contains(msg.X, msg.Y) {
				m.togglePanel(btn.name)
				return m, nil
			}
		}
		if m.inputVisible && m.inputCloseRect.contains(msg.X, msg.Y) {
			m.togglePanel("Input")
			return m, nil
		}
		if m.stdoutVisible && m.stdoutCloseRect.contains(msg.X, msg.Y) {
			m.togglePanel("Stdout")
			return m, nil
		}
		if m.stderrVisible && m.stderrCloseRect.contains(msg.X, msg.Y) {
			m.togglePanel("Stderr")
			return m, nil
		}
		if m.outputDividerHit(msg.X, msg.Y) {
			m.draggingDivider = true
			m.resizeOutputSplitFromX(msg.X)
			m.statusErr = false
			m.statusText = "Dragging stdout/stderr split."
			return m, nil
		}
		if m.jobsRect.contains(msg.X, msg.Y) {
			m.focus = focusJobs
			row := msg.Y - (m.jobsRect.y + 2) + m.jobsVP.YOffset
			if row >= 0 && row < len(m.jobs) {
				m.selectedIdx = row
				m.selectedID = m.jobs[row].RunID
				m.clearFilter()
				m.refreshJobsViewport(true)
				m.stdoutFollow = true
				m.stderrFollow = true
				if cmd := m.reloadSelectedLogs(); cmd != nil {
					return m, cmd
				}
			}
			return m, nil
		}
		for i, r := range m.actionRects {
			if r.contains(msg.X, msg.Y) {
				m.actionIdx = i
				m.syncPromptMeta()
				m.focus = focusPrompt
				if m.busy {
					return m, nil
				}
				return m, m.openAction()
			}
		}
		if m.promptRect.contains(msg.X, msg.Y) {
			m.focus = focusPrompt
			m.prompt.Focus()
			return m, nil
		}
		if m.inputVisible && m.inputRect.contains(msg.X, msg.Y) {
			m.focus = focusInput
			m.beginSelection(focusInput, msg.X, msg.Y)
			return m, nil
		}
		if m.stdoutVisible && m.stdoutRect.contains(msg.X, msg.Y) {
			m.focus = focusStdout
			m.beginSelection(focusStdout, msg.X, msg.Y)
			return m, nil
		}
		if m.stderrVisible && m.stderrRect.contains(msg.X, msg.Y) {
			m.focus = focusStderr
			m.beginSelection(focusStderr, msg.X, msg.Y)
			return m, nil
		}
	case tea.MouseActionMotion:
		if m.draggingDivider {
			m.resizeOutputSplitFromX(msg.X)
			return m, nil
		}
		if m.selecting {
			m.updateSelection(msg.X, msg.Y)
			m.refreshLogViewports()
			return m, nil
		}
	case tea.MouseActionRelease:
		if m.draggingDivider {
			m.draggingDivider = false
			m.statusErr = false
			m.statusText = fmt.Sprintf("Output split set to %d%% stdout / %d%% stderr.", int(m.outputSplit*100), int((1-m.outputSplit)*100))
			return m, nil
		}
		if m.selecting {
			m.updateSelection(msg.X, msg.Y)
			m.finishSelection()
			m.refreshLogViewports()
			return m, nil
		}
	}

	return m, nil
}

// selectionPaneInfo returns the rect and viewport for the given selectable pane.
func (m *model) selectionPaneInfo(pane paneFocus) (rect, *viewport.Model, string) {
	switch pane {
	case focusInput:
		return m.inputRect, &m.inputVP, m.inputContent
	case focusStdout:
		return m.stdoutRect, &m.stdoutVP, m.stdoutContent
	case focusStderr:
		return m.stderrRect, &m.stderrVP, m.stderrContent
	}
	return rect{}, nil, ""
}

// paneWrappedLines reproduces the exact line slice the viewport renders from,
// so screen coordinates can be mapped to characters precisely.
func (m *model) paneWrappedLines(pane paneFocus) []string {
	_, vp, content := m.selectionPaneInfo(pane)
	if vp == nil {
		return nil
	}
	wrapped := wrapViewportContent(content, vp.Width)
	return strings.Split(wrapped, "\n")
}

// pointToCell maps an absolute screen coordinate to a (line, col) index into the
// pane's wrapped content. The coordinate is clamped into the content rectangle so
// dragging past an edge keeps selecting the nearest cell.
func (m *model) pointToCell(pane paneFocus, x, y int) (line, col int) {
	r, vp, _ := m.selectionPaneInfo(pane)
	if vp == nil {
		return 0, 0
	}
	contentTop := r.y + 2
	contentLeft := r.x + 2
	contentH := panelViewportHeight(r.h)

	relY := clampInt(y-contentTop, 0, max(0, contentH-1))
	line = vp.YOffset + relY

	lines := m.paneWrappedLines(pane)
	if len(lines) == 0 {
		return 0, 0
	}
	line = clampInt(line, 0, len(lines)-1)

	// Column is measured in visible cells; strip ANSI before width math.
	plain := ansi.Strip(lines[line])
	maxCol := len([]rune(plain))
	col = clampInt(x-contentLeft, 0, maxCol)
	return line, col
}

func (m *model) beginSelection(pane paneFocus, x, y int) {
	line, col := m.pointToCell(pane, x, y)
	m.selecting = true
	m.selectPane = pane
	m.selAnchorLine = line
	m.selAnchorCol = col
	m.selEndLine = line
	m.selEndCol = col
	m.refreshLogViewports()
}

func (m *model) updateSelection(x, y int) {
	if !m.selecting {
		return
	}
	m.autoScrollSelection(y)
	line, col := m.pointToCell(m.selectPane, x, y)
	m.selEndLine = line
	m.selEndCol = col
}

// autoScrollSelection scrolls the active selection pane when the drag cursor
// reaches (or passes) the top or bottom content edge, so the user can extend a
// selection beyond the currently visible lines. Scroll speed grows with how far
// past the edge the cursor is.
func (m *model) autoScrollSelection(y int) {
	r, vp, _ := m.selectionPaneInfo(m.selectPane)
	if vp == nil {
		return
	}
	contentTop := r.y + 2
	contentH := panelViewportHeight(r.h)
	contentBottom := contentTop + contentH - 1
	maxOffset := max(0, vp.TotalLineCount()-vp.Height)

	switch {
	case y > contentBottom:
		if vp.YOffset >= maxOffset {
			return
		}
		step := clampInt(y-contentBottom, 1, 5)
		vp.YOffset = clampInt(vp.YOffset+step, 0, maxOffset)
		// Following content would fight the user's scroll; pin it off.
		if m.selectPane == focusStdout {
			m.stdoutFollow = false
		} else if m.selectPane == focusStderr {
			m.stderrFollow = false
		}
	case y < contentTop:
		if vp.YOffset <= 0 {
			return
		}
		step := clampInt(contentTop-y, 1, 5)
		vp.YOffset = clampInt(vp.YOffset-step, 0, maxOffset)
		if m.selectPane == focusStdout {
			m.stdoutFollow = false
		} else if m.selectPane == focusStderr {
			m.stderrFollow = false
		}
	}
}

// orderedSelection returns the selection bounds normalized so start <= end.
func (m *model) orderedSelection() (startLine, startCol, endLine, endCol int) {
	startLine, startCol = m.selAnchorLine, m.selAnchorCol
	endLine, endCol = m.selEndLine, m.selEndCol
	if startLine > endLine || (startLine == endLine && startCol > endCol) {
		startLine, startCol, endLine, endCol = endLine, endCol, startLine, startCol
	}
	return
}

// selectedText extracts the currently selected substring from the pane's
// wrapped content, joining multi-line selections with newlines.
func (m *model) selectedText() string {
	lines := m.paneWrappedLines(m.selectPane)
	if len(lines) == 0 {
		return ""
	}
	startLine, startCol, endLine, endCol := m.orderedSelection()
	startLine = clampInt(startLine, 0, len(lines)-1)
	endLine = clampInt(endLine, 0, len(lines)-1)

	var b strings.Builder
	for ln := startLine; ln <= endLine; ln++ {
		runes := []rune(ansi.Strip(lines[ln]))
		lo, hi := 0, len(runes)
		if ln == startLine {
			lo = clampInt(startCol, 0, len(runes))
		}
		if ln == endLine {
			hi = clampInt(endCol, 0, len(runes))
		}
		if lo > hi {
			lo = hi
		}
		b.WriteString(string(runes[lo:hi]))
		if ln != endLine {
			b.WriteByte('\n')
		}
	}
	return b.String()
}

func (m *model) hasSelection() bool {
	if !m.selecting {
		return false
	}
	return m.selAnchorLine != m.selEndLine || m.selAnchorCol != m.selEndCol
}

func (m *model) clearSelection() {
	m.selecting = false
	m.selAnchorLine, m.selAnchorCol = 0, 0
	m.selEndLine, m.selEndCol = 0, 0
}

func (m *model) finishSelection() {
	defer m.clearSelection()
	if !m.hasSelection() {
		return
	}
	text := m.selectedText()
	if strings.TrimSpace(text) == "" {
		return
	}
	if err := clipboard.WriteAll(text); err != nil {
		m.statusErr = true
		m.statusText = "Copy failed: " + err.Error()
		return
	}
	lineCount := strings.Count(text, "\n") + 1
	m.statusErr = false
	m.statusText = fmt.Sprintf("Copied %d chars (%d lines) to clipboard.", len([]rune(text)), lineCount)
}

// highlightSelection wraps the selected cell ranges of the pane's wrapped
// content with a reverse-video style and returns the full content string with
// highlight escapes injected, ready to hand to viewport.SetContent.
func (m *model) highlightSelection(pane paneFocus, wrapped string) string {
	if !m.selecting || m.selectPane != pane || !m.hasSelection() {
		return wrapped
	}
	lines := strings.Split(wrapped, "\n")
	startLine, startCol, endLine, endCol := m.orderedSelection()
	if startLine >= len(lines) {
		return wrapped
	}
	endLine = clampInt(endLine, 0, len(lines)-1)
	for ln := startLine; ln <= endLine; ln++ {
		runes := []rune(ansi.Strip(lines[ln]))
		lo, hi := 0, len(runes)
		if ln == startLine {
			lo = clampInt(startCol, 0, len(runes))
		}
		if ln == endLine {
			hi = clampInt(endCol, 0, len(runes))
		}
		if lo >= hi {
			continue
		}
		before := string(runes[:lo])
		sel := string(runes[lo:hi])
		after := string(runes[hi:])
		lines[ln] = before + selectionStyle.Render(sel) + after
	}
	return strings.Join(lines, "\n")
}
