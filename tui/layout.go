package main

import (
	"github.com/charmbracelet/bubbles/viewport"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
	"strings"
)

func (m model) outputDividerHit(x, y int) bool {
	if !m.stdoutVisible || !m.stderrVisible || m.dividerRect.h <= 0 {
		return false
	}
	hit := m.dividerRect
	hit.x--
	hit.w += 2
	return hit.contains(x, y)
}

func (m *model) resizeOutputSplitFromX(x int) {
	if !m.stdoutVisible || !m.stderrVisible {
		return
	}
	// The split is measured within the stdout/stderr region, which begins
	// at the stdout panel's x and spans to the right edge. When the Input
	// panel is visible it occupies a column to the left, so origin/width
	// derive from the live stdout rect rather than the whole main area.
	restX := m.stdoutRect.x
	restW := m.width - restX
	if restW <= 41 {
		return
	}
	m.outputSplit = clampOutputSplit(float64(x-restX) / float64(restW-1))
	m.layout()
	m.refreshViewports()
}

func clampOutputSplit(ratio float64) float64 {
	if ratio < 0.25 {
		return 0.25
	}
	if ratio > 0.75 {
		return 0.75
	}
	return ratio
}

func (m *model) syncPromptMeta() {
	action := m.actions[m.actionIdx]
	m.prompt.Placeholder = action.Placeholder
}

func (m *model) setModalContent(raw string) {
	if m.modalVP.Width <= 0 || m.modalVP.Height <= 0 {
		m.modalVP = viewport.New(0, 0)
	}
	m.modalVP.SetContent(raw)
	m.modalVP.GotoTop()
}

func (m *model) layout() {
	if m.width <= 0 || m.height <= 0 {
		return
	}
	headerH := 3
	footerH := 8
	bodyY := headerH
	bodyH := m.height - headerH - footerH
	if bodyH < 6 {
		bodyH = 6
	}

	jobsW := clampInt(max(28, m.width/4), 28, 42)
	if jobsW > m.width-30 {
		jobsW = max(24, m.width/3)
	}
	mainW := max(20, m.width-jobsW-1)

	m.jobsRect = rect{x: 0, y: bodyY, w: jobsW, h: bodyH}
	mainX := jobsW + 1

	// Reset every main panel rect; the branches below only set the visible
	// ones, so hidden panels keep a zero rect and never hit-test.
	m.inputRect = rect{}
	m.stdoutRect = rect{}
	m.stderrRect = rect{}
	m.dividerRect = rect{}

	// The Input panel is an equal-width column to the LEFT of the
	// stdout/stderr pair. We carve it off first, then run the existing
	// stdout/stderr split logic on the remaining width so the divider drag
	// behavior is preserved. Column count = number of visible main panels
	// (input counts as one; stdout+stderr together count as one or two).
	restX := mainX
	restW := mainW
	if m.inputVisible {
		visibleCols := 1 // input
		if m.stdoutVisible {
			visibleCols++
		}
		if m.stderrVisible {
			visibleCols++
		}
		if m.stdoutVisible || m.stderrVisible {
			inputW := mainW / visibleCols
			inputW = clampInt(inputW, 20, mainW-21)
			m.inputRect = rect{x: mainX, y: bodyY, w: inputW, h: bodyH}
			restX = mainX + inputW + 1
			restW = mainW - inputW - 1
		} else {
			// Input is the only visible main panel: full width.
			m.inputRect = rect{x: mainX, y: bodyY, w: mainW, h: bodyH}
			restX = mainX
			restW = 0
		}
	}

	if m.stdoutVisible && m.stderrVisible {
		stdoutW := int(float64(restW-1) * m.outputSplit)
		stdoutW = clampInt(stdoutW, 20, restW-21)
		stderrW := restW - stdoutW - 1
		m.stdoutRect = rect{x: restX, y: bodyY, w: stdoutW, h: bodyH}
		m.dividerRect = rect{x: restX + stdoutW, y: bodyY, w: 1, h: bodyH}
		m.stderrRect = rect{x: restX + stdoutW + 1, y: bodyY, w: stderrW, h: bodyH}
	} else if m.stdoutVisible {
		m.stdoutRect = rect{x: restX, y: bodyY, w: restW, h: bodyH}
	} else if m.stderrVisible {
		m.stderrRect = rect{x: restX, y: bodyY, w: restW, h: bodyH}
	}

	m.promptRect = rect{x: 0, y: bodyY + bodyH, w: m.width, h: footerH}
	m.prompt.Width = max(12, m.width-26)
	for i := range m.fields {
		if m.fields[i].spec.Kind == fieldText {
			m.fields[i].input.Width = max(12, m.width-34)
		}
	}
	m.layoutActionRects()
	m.layoutHeaderButtons()
	m.layoutCloseButtons()
	m.resizeViewport(&m.jobsVP, panelContentWidth(m.jobsRect.w), panelViewportHeight(m.jobsRect.h))
	if m.inputVisible {
		m.resizeViewport(&m.inputVP, panelContentWidth(m.inputRect.w), panelViewportHeight(m.inputRect.h))
	}
	if m.stdoutVisible {
		m.resizeViewport(&m.stdoutVP, panelContentWidth(m.stdoutRect.w), panelViewportHeight(m.stdoutRect.h))
	}
	if m.stderrVisible {
		m.resizeViewport(&m.stderrVP, panelContentWidth(m.stderrRect.w), panelViewportHeight(m.stderrRect.h))
	}

	modalW := clampInt(m.width-12, 40, 120)
	modalH := clampInt(m.height-8, 12, 40)
	m.resizeViewport(&m.modalVP, modalW-4, modalH-4)
}

func (m *model) resizeViewport(vp *viewport.Model, width, height int) {
	if width < 0 {
		width = 0
	}
	if height < 0 {
		height = 0
	}
	vp.Width = width
	vp.Height = height
}

func (m *model) layoutActionRects() {
	buttonX := 2
	buttonY := m.promptRect.y + 3
	m.actionRects = make([]rect, 0, len(m.actions))
	for i, action := range m.actions {
		btnW := lipgloss.Width(actionButton(action.Name, i == m.actionIdx))
		m.actionRects = append(m.actionRects, rect{x: buttonX, y: buttonY, w: btnW, h: 1})
		buttonX += btnW + 1
	}
}

func (m *model) refreshViewports() {
	m.refreshJobsViewport(false)
	m.refreshLogViewports()
}

func (m *model) refreshLogViewports() {
	if m.inputVisible {
		prev := m.inputVP.YOffset
		wrapped := wrapViewportContent(m.inputContent, m.inputVP.Width)
		m.inputVP.SetContent(m.highlightSelection(focusInput, wrapped))
		m.inputVP.YOffset = clampInt(prev, 0, max(0, m.inputVP.TotalLineCount()-m.inputVP.Height))
	}
	if m.stdoutVisible {
		prev := m.stdoutVP.YOffset
		wrapped := wrapViewportContent(m.stdoutContent, m.stdoutVP.Width)
		m.stdoutVP.SetContent(m.highlightSelection(focusStdout, wrapped))
		if m.stdoutFollow {
			m.stdoutVP.GotoBottom()
		} else {
			m.stdoutVP.YOffset = clampInt(prev, 0, max(0, m.stdoutVP.TotalLineCount()-m.stdoutVP.Height))
		}
	}
	if m.stderrVisible {
		prev := m.stderrVP.YOffset
		wrapped := wrapViewportContent(m.stderrContent, m.stderrVP.Width)
		m.stderrVP.SetContent(m.highlightSelection(focusStderr, wrapped))
		if m.stderrFollow {
			m.stderrVP.GotoBottom()
		} else {
			m.stderrVP.YOffset = clampInt(prev, 0, max(0, m.stderrVP.TotalLineCount()-m.stderrVP.Height))
		}
	}
}

func (m *model) refreshJobsViewport(ensureSelectionVisible bool) {
	// Only decorate the display copy. Actions always use the complete run ID.
	counts := make(map[string]int, len(m.jobs))
	for _, job := range m.jobs {
		counts[job.Name]++
	}
	var lines []string
	for i, job := range m.jobs {
		if counts[job.Name] > 1 && len(job.RunID) >= 4 {
			job.Name += " · " + job.RunID[len(job.RunID)-4:]
		}
		lines = append(lines, m.renderJobLine(i, job))
	}
	if len(lines) == 0 {
		lines = []string{"No runner jobs in this scope yet."}
	}
	prev := m.jobsVP.YOffset
	m.jobsVP.SetContent(strings.Join(lines, "\n"))
	maxOffset := max(0, len(lines)-m.jobsVP.Height)
	if ensureSelectionVisible && m.selectedIdx >= 0 && m.selectedIdx < len(m.jobs) {
		if m.selectedIdx < prev {
			m.jobsVP.YOffset = m.selectedIdx
		} else if m.selectedIdx >= prev+m.jobsVP.Height {
			m.jobsVP.YOffset = m.selectedIdx - m.jobsVP.Height + 1
		} else {
			m.jobsVP.YOffset = clampInt(prev, 0, maxOffset)
		}
		m.jobsPinnedBottom = m.isViewportNearBottom(m.jobsVP)
	} else if m.jobsPinnedBottom {
		m.jobsVP.GotoBottom()
	} else {
		m.jobsVP.YOffset = clampInt(prev, 0, maxOffset)
	}
}

func (m model) isViewportNearBottom(vp viewport.Model) bool {
	maxOffset := max(0, vp.TotalLineCount()-vp.Height)
	return vp.YOffset >= maxOffset-1
}

func wrapViewportContent(content string, width int) string {
	if width <= 0 || content == "" {
		return content
	}
	return ansi.Hardwrap(normalizeLogForViewport(content), width, true)
}

func normalizeLogForViewport(content string) string {
	// Carriage returns are the main display hazard: tools like `go mod
	// download`, skopeo/buildah, and progress bars terminate lines with a
	// bare \r (or \r\n) to overwrite in place. Rendered raw, that \r returns
	// the terminal cursor to column 0 mid-frame and corrupts the panel
	// layout. Collapse all \r\n and bare \r to \n so each update becomes its
	// own line that stays inside the panel.
	content = strings.ReplaceAll(content, "\r\n", "\n")
	content = strings.ReplaceAll(content, "\r", "\n")
	// Strip any remaining ANSI escape sequences (colors, cursor moves) so
	// nothing can reposition the terminal cursor or bleed styling across the
	// panel border.
	content = ansi.Strip(content)
	// Drop other control characters that can desync the renderer.
	content = strings.ReplaceAll(content, "\x00", "")
	content = strings.ReplaceAll(content, "\x08", "")
	return content
}
