package main

import (
	"fmt"
	"github.com/charmbracelet/lipgloss"
	"strings"
	"time"
)

func (m model) View() string {
	if m.width == 0 || m.height == 0 {
		return "Loading runner-mcp…"
	}

	header := m.renderHeader()
	body := m.renderBody()
	footer := m.renderFooter()
	base := lipgloss.JoinVertical(lipgloss.Left, header, body, footer)

	if !m.modalOpen {
		return base
	}
	return lipgloss.Place(m.width, m.height, lipgloss.Center, lipgloss.Center, m.renderModal(), lipgloss.WithWhitespaceChars(" "))
}

func (m model) renderHeader() string {
	active, exited, unavailable := 0, 0, 0
	for _, job := range m.jobs {
		if job.State == "unavailable" {
			unavailable++
		} else if !isActiveRun(job) {
			exited++
		} else {
			active++
		}
	}

	title := titleStyle.Render("runner-mcp")
	scope := mutedStyle.Render(trimMiddle(m.scopeDir, max(24, m.width-46)))
	autoLabel := "auto:on"
	autoStyle := chipStyle
	if !m.autoMode {
		autoLabel = "auto:off"
		autoStyle = secondaryChipStyle
	}
	stats := chipStyle.Render(fmt.Sprintf("%d active", active)) + " " + secondaryChipStyle.Render(fmt.Sprintf("%d exited", exited)) + " " + autoStyle.Render(autoLabel)
	if unavailable > 0 {
		stats += fmt.Sprintf(" %d unavailable", unavailable)
	}
	leftLine1 := lipgloss.JoinHorizontal(lipgloss.Left, title, "  ", scope, "  ", stats)

	// Panel toggle buttons, right-justified into the empty top-right corner of
	// line 1. We compose line 1 as: left content + filler + bar, so the
	// buttons sit flush right without touching the left-side content. The
	// button hit-rects come from headerToggleBar (already right-justified).
	bar, _ := m.headerToggleBar()
	barW := lipgloss.Width(strings.TrimLeft(bar, " "))
	leftW := lipgloss.Width(leftLine1)
	avail := max(1, m.width-2) // usable width inside Padding(1,1,0,1)
	gap := avail - leftW - barW
	var line1 string
	if gap >= 1 {
		line1 = leftLine1 + strings.Repeat(" ", gap) + strings.TrimLeft(bar, " ")
	} else {
		// Not enough room to sit side by side; keep the buttons (they're the
		// interactive element) and let the left content be clipped by MaxWidth.
		line1 = lipgloss.NewStyle().MaxWidth(max(1, avail-barW-1)).Render(leftLine1) + " " + strings.TrimLeft(bar, " ")
	}

	job := m.selectedJob()
	detail := "Select a run to inspect logs and collaborate through runner."
	if job != nil {
		parts := []string{statusBadge(job.State, job.Result, job.Agent.TurnState)}
		if job.RemoteSession {
			location := job.Cwd
			if location == "" {
				location = job.RemoteRunnerDir
			}
			parts = append(parts, warningStyle.Render("remote "+trimMiddle(location, max(12, m.width-30))))
		}
		if job.State != "unavailable" {
			parts = append(parts, boldStyle.Render(trimMiddle(job.Name, 32)),
				mutedStyle.Render(fmt.Sprintf("started %s ago", humanDuration(int(time.Now().Unix()-job.StartedAt)))))
		}
		if job.Agent.Runtime != "" {
			parts = append(parts, fmt.Sprintf("%s turn %d", job.Agent.Runtime, job.Agent.Turn))
			if job.Agent.Stalled {
				parts = append(parts, warningStyle.Render(fmt.Sprintf("stalled %ds", job.Agent.IdleSec)))
			}
		}
		if job.RestartCount > 0 {
			parts = append(parts, fmt.Sprintf("restarts %d", job.RestartCount))
		}
		if job.PID > 0 && job.State != "exited" {
			parts = append(parts, mutedStyle.Render(fmt.Sprintf("pid %d", job.PID)))
		}
		if len(job.Endpoints) > 0 {
			parts = append(parts, endpointStyle.Render(strings.Join(job.Endpoints, "  ")))
		}
		if job.Description != "" {
			parts = append(parts, mutedStyle.Render(trimMiddle(job.Description, 50)))
		}
		detail = strings.Join(parts, "  ")
	}
	line2 := lipgloss.NewStyle().MaxWidth(max(1, m.width-2)).Render(detail)
	return lipgloss.NewStyle().
		Width(m.width).
		Padding(1, 1, 0, 1).
		Render(line1 + "\n" + line2)
}

// panelToggles lists the header button bar entries in render order. Jobs is
// always active and not toggleable; the rest mirror panel visibility.
func (m model) panelToggles() []struct {
	name   string
	active bool
	fixed  bool
} {
	return []struct {
		name   string
		active bool
		fixed  bool
	}{
		{"Input", m.inputVisible, false},
		{"Stdout", m.stdoutVisible, false},
		{"Stderr", m.stderrVisible, false},
	}
}

// headerToggleBar renders the clickable panel-toggle button bar and returns
// the rects each button occupies on screen. The header is drawn with top
// padding 1 and left padding 1, and the bar is the third content line, so
// buttons live at screen y=3 with x starting at 1. Active panels use
// chipStyle (highlighted); inactive ones use mutedToggleStyle (disabled
// look). Keeping render and rect math in one place keeps hit-testing exact.
// headerToggleBar renders the panel open/close buttons (Jobs|Input|Stdout|
// Stderr) and returns the rendered string plus the clickable screen rects for
// each button. The bar is RIGHT-JUSTIFIED to the top-right corner of the
// header (on line 1, the title row), occupying the empty space there without
// disturbing the left-side title/scope/stats/detail content.
func (m model) headerToggleBar() (string, []headerButton) {
	const barY = 1 // top line (line 1), where the right side is empty

	toggles := m.panelToggles()
	// Build the chip strings first so we know the total bar width.
	chips := make([]string, 0, len(toggles))
	widths := make([]int, 0, len(toggles))
	total := 0
	for i, t := range toggles {
		style := mutedToggleStyle
		if t.active {
			style = chipStyle
		}
		chip := style.Render(t.name)
		w := lipgloss.Width(chip)
		chips = append(chips, chip)
		widths = append(widths, w)
		total += w
		if i < len(toggles)-1 {
			total++ // single-space gap between chips
		}
	}

	// Right edge: header has Padding(1,1,0,1), so usable content ends at
	// screen column m.width-2 (1 col right padding). Start the bar so it
	// ends there.
	startX := m.width - 1 - total
	if startX < 1 {
		startX = 1
	}

	x := startX
	buttons := make([]headerButton, 0, len(toggles))
	for i := range toggles {
		buttons = append(buttons, headerButton{name: toggles[i].name, rect: rect{x: x, y: barY, w: widths[i], h: 1}})
		x += widths[i]
		if i < len(toggles)-1 {
			x++ // the gap
		}
	}

	// Left-pad with spaces so the joined chips sit flush to the right edge.
	pad := startX - 1 // content begins at screen col 1 (after left padding)
	if pad < 0 {
		pad = 0
	}
	bar := strings.Repeat(" ", pad) + strings.Join(chips, " ")
	return bar, buttons
}

func (m *model) layoutHeaderButtons() {
	_, buttons := m.headerToggleBar()
	m.headerButtons = buttons
}

func (m model) renderBody() string {
	jobsPanel := panelStyle.Width(panelBlockWidth(m.jobsRect.w)).Height(panelBlockHeight(m.jobsRect.h)).Render(
		panelTitleStyle.Copy().Background(colorPanel).Render("Jobs") + "\n" + m.jobsVP.View(),
	)

	mainPanels := []string{jobsPanel}
	if m.inputVisible {
		title := "Input"
		if m.focus == focusInput {
			title += " • focus"
		}
		content := m.inputVP.View()
		if strings.TrimSpace(content) == "" {
			content = mutedStyle.Render("No command or prompt captured.")
		}
		titleLine := panelTitleWithClose(title, panelContentWidth(m.inputRect.w), colorPanel)
		mainPanels = append(mainPanels, inputPanelStyle.Width(panelBlockWidth(m.inputRect.w)).Height(panelBlockHeight(m.inputRect.h)).Render(titleLine+"\n"+content))
	}
	if m.stdoutVisible {
		title := "Stdout"
		if m.filterActive {
			title = "Stdout grep"
		}
		if m.focus == focusStdout {
			title += " • focus"
		}
		content := m.stdoutVP.View()
		if strings.TrimSpace(content) == "" {
			content = mutedStyle.Render("No stdout captured yet.")
		}
		titleLine := panelTitleWithClose(title, panelContentWidth(m.stdoutRect.w), colorPanel)
		mainPanels = append(mainPanels, stdoutPanelStyle.Width(panelBlockWidth(m.stdoutRect.w)).Height(panelBlockHeight(m.stdoutRect.h)).Render(titleLine+"\n"+content))
	}
	if m.stdoutVisible && m.stderrVisible {
		dividerGlyph := "│"
		divider := dividerStyle
		if m.draggingDivider {
			dividerGlyph = "┃"
			divider = divider.Foreground(colorTeal)
		}
		mainPanels = append(mainPanels, divider.Render(dividerGlyph))
	}
	if m.stderrVisible {
		title := "Stderr"
		if m.filterActive {
			title = "Stderr grep"
		}
		if m.focus == focusStderr {
			title += " • focus"
		}
		content := m.stderrVP.View()
		if strings.TrimSpace(content) == "" {
			content = mutedStyle.Render("No stderr captured yet.")
		}
		titleLine := panelTitleWithClose(title, panelContentWidth(m.stderrRect.w), colorPanel2)
		mainPanels = append(mainPanels, stderrPanelStyle.Width(panelBlockWidth(m.stderrRect.w)).Height(panelBlockHeight(m.stderrRect.h)).Render(titleLine+"\n"+content))
	}

	return lipgloss.JoinHorizontal(lipgloss.Top, mainPanels...)
}

// panelTitleWithClose renders a panel's title line with a right-aligned [x]
// close button, fitted to the panel's content width. The title is truncated
// if it would collide with the [x]. contentWidth is panelContentWidth(rect.w).
func panelTitleWithClose(title string, contentWidth int, bg lipgloss.Color) string {
	const closeLabel = "[x]"
	// Carry the panel's background through the title + close segments so the
	// title row blends into the panel instead of punching through to the
	// terminal's default (black) background.
	titleStyle := panelTitleStyle.Copy().Background(bg)
	closeStyle := closeButtonStyle.Copy().Background(bg)
	closeW := len(closeLabel)
	if contentWidth <= closeW {
		return closeStyle.Render(closeLabel)
	}
	titleRoom := contentWidth - closeW - 1
	titleText := trimRight(title, max(1, titleRoom))
	gap := contentWidth - lipgloss.Width(titleText) - closeW
	if gap < 1 {
		gap = 1
	}
	filler := lipgloss.NewStyle().Background(bg).Render(strings.Repeat(" ", gap))
	return titleStyle.Render(titleText) + filler + closeStyle.Render(closeLabel)
}

// closeButtonRect returns the screen rect of a panel's [x] close button given
// the panel's rect. The panel has a 1-cell border and 1-cell horizontal
// padding, so the content area starts at r.x+2 and the title sits on r.y+1.
// The [x] is right-aligned within the content width (3 cells wide).
func closeButtonRect(r rect) rect {
	if r.w <= 0 || r.h <= 0 {
		return rect{}
	}
	cw := panelContentWidth(r.w)
	if cw <= 3 {
		return rect{x: r.x + 2, y: r.y + 1, w: 3, h: 1}
	}
	return rect{x: r.x + 2 + (cw - 3), y: r.y + 1, w: 3, h: 1}
}

func (m *model) layoutCloseButtons() {
	if m.inputVisible {
		m.inputCloseRect = closeButtonRect(m.inputRect)
	} else {
		m.inputCloseRect = rect{}
	}
	if m.stdoutVisible {
		m.stdoutCloseRect = closeButtonRect(m.stdoutRect)
	} else {
		m.stdoutCloseRect = rect{}
	}
	if m.stderrVisible {
		m.stderrCloseRect = closeButtonRect(m.stderrRect)
	} else {
		m.stderrCloseRect = rect{}
	}
}

func (m model) renderFooter() string {
	action := m.actions[m.actionIdx]

	buttons := make([]string, 0, len(m.actions))
	for i, action := range m.actions {
		selected := i == m.actionIdx
		btn := actionButton(action.Name, selected)
		buttons = append(buttons, btn)
	}

	description := action.Description
	if action.Warning != "" {
		description = action.Warning + "  " + action.Description
	}
	if job := m.selectedJob(); action.Command == "restart" && job != nil && job.Agent.Runtime != "" {
		description = "Agent conversation. Send runId and ask through the agent tool to redirect or continue."
	}
	if m.busy {
		description = fmt.Sprintf("Running %s…", m.busyAction)
		if m.cancelWait != nil {
			description += " Esc stops waiting. Kill stops the selected run."
		}
	}

	statusLine := m.statusText
	if statusLine == "" {
		statusLine = "Tab cycles actions. Enter runs the selected action. Mouse wheel scrolls panes. Drag divider or [ ] resizes output split."
	}
	descStyle := mutedStyle
	if action.Warning != "" {
		descStyle = warningStyle
	}
	statusStyle := statusMutedStyle
	if m.statusErr {
		statusStyle = errorStyle
	}

	header := "Action Prompt"
	promptLine := promptLabelStyle.Render(action.Name) + " " + mutedStyle.Render("Enter opens command fields")
	fieldLine := descStyle.Render(trimRight(description, max(1, m.width-4)))
	commandLine := statusStyle.Render(trimRight(statusLine, max(1, m.width-4)))
	helpLine := helpStyle.Render("Tab cycles actions. Enter opens the command. a toggles auto-mode. 1/2/3 toggle stdout/stderr/input panels. Mouse clicks select actions.")
	if m.commandMode {
		header = fmt.Sprintf("Command: %s", action.Name)
		promptLine = m.renderActiveField()
		fieldLine = m.renderFieldSummary()
		commandLine = statusStyle.Render(trimRight(statusLine, max(1, m.width-4)))
		helpLine = helpStyle.Render("Tab next field  Shift+Tab previous  Up/Down enum  Enter submit  Esc cancel")
	}

	content := []string{
		panelTitleStyle.Render(header),
		promptLine,
		strings.Join(buttons, " "),
		fieldLine,
		commandLine,
		helpLine,
	}
	return footerPanelStyle.Width(panelBlockWidth(m.width)).Height(panelBlockHeight(m.promptRect.h)).Render(strings.Join(content, "\n"))
}

func (m model) renderActiveField() string {
	if len(m.fields) == 0 || m.fieldIdx < 0 || m.fieldIdx >= len(m.fields) {
		return mutedStyle.Render("No fields.")
	}
	field := m.fields[m.fieldIdx]
	label := field.spec.Label
	if field.spec.Required {
		label += "*"
	}
	prefix := promptLabelStyle.Render(label) + " "
	switch field.spec.Kind {
	case fieldText:
		return prefix + field.input.View()
	case fieldEnum:
		return prefix + m.renderEnumOptions(field)
	default:
		return prefix
	}
}

func (m model) renderEnumOptions(field commandField) string {
	parts := make([]string, 0, len(field.spec.Options))
	for i, option := range field.spec.Options {
		if i == field.enumIndex {
			parts = append(parts, selectedActionButtonStyle.Render(option))
		} else {
			parts = append(parts, actionButtonStyle.Render(option))
		}
	}
	return strings.Join(parts, " ")
}

func (m model) renderFieldSummary() string {
	if len(m.fields) == 0 {
		return mutedStyle.Render("No fields required.")
	}
	parts := make([]string, 0, len(m.fields))
	for i, field := range m.fields {
		label := field.spec.Label
		if field.spec.Required {
			label += "*"
		}
		value := m.fieldValue(field)
		if value == "" {
			value = "-"
		}
		text := fmt.Sprintf("%s=%s", label, trimRight(value, 18))
		if i == m.fieldIdx {
			parts = append(parts, selectedFieldStyle.Render(text))
		} else {
			parts = append(parts, mutedStyle.Render(text))
		}
	}
	return trimRight(strings.Join(parts, "  "), max(1, m.width-4))
}

func (m model) fieldValue(field commandField) string {
	switch field.spec.Kind {
	case fieldText:
		return strings.TrimSpace(field.input.Value())
	case fieldEnum:
		if len(field.spec.Options) > 0 && field.enumIndex >= 0 && field.enumIndex < len(field.spec.Options) {
			return field.spec.Options[field.enumIndex]
		}
	}
	return ""
}

func (m model) renderModal() string {
	title := panelTitleStyle.Render(strings.ToUpper(m.modalTitle))
	body := m.modalVP.View()
	if strings.TrimSpace(body) == "" {
		body = mutedStyle.Render("No output.")
	}
	content := title + "\n" + body + "\n" + helpStyle.Render("Esc closes this result view.")
	return modalStyle.Width(m.modalVP.Width + 2).Height(m.modalVP.Height + 2).Render(content)
}

func (m model) renderJobLine(i int, job runSummary) string {
	width := max(1, m.jobsVP.Width)
	nameWidth := clampInt(width-12, 8, 24)
	name := job.Name
	if job.RemoteSession {
		name = "↗ " + name
	}
	started := ""
	if job.StartedAt > 0 {
		started = humanStartedAt(job.StartedAt)
	}
	line := fmt.Sprintf("%s %-*s %6s", jobStateToken(job.State, job.Result, job.Agent.TurnState), nameWidth, trimMiddle(name, nameWidth), started)
	if job.StderrCount > 0 {
		line += " err"
	}
	if job.State != "exited" && job.PID > 0 {
		line += " run"
	}
	if i == m.selectedIdx {
		return selectedJobStyle.Render(padRight("> "+trimRight(line, max(1, width-2)), width))
	}
	return jobStyle.Render(padRight("  "+trimRight(line, max(1, width-2)), width))
}
