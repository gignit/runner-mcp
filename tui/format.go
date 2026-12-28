package main

import (
	"fmt"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
	"sort"
	"strings"
	"time"
	"unicode"
)

func sortJobs(jobs []runSummary) []runSummary {
	sort.SliceStable(jobs, func(i, j int) bool {
		return jobs[i].StartedAt < jobs[j].StartedAt
	})
	return jobs
}

// statusBadge renders a run's state chip. turnState is the sub-agent turn
// outcome (empty for regular runs): a sub-agent whose turn is complete shows
// DONE even while its backend process is still running, because the reply is
// already final.
func statusBadge(state, result, turnState string) string {
	if turnState == "failed" || turnState == "interrupted" {
		return failedBadgeStyle.Render(strings.ToUpper(turnState))
	}
	label := strings.ToUpper(state)
	style := chipStyle
	switch state {
	case "running":
		style = runningBadgeStyle
		if turnState == "complete" {
			style = successBadgeStyle
			label = "DONE"
		}
	case "starting":
		style = secondaryChipStyle
	case "exited":
		if result == "failed" {
			style = failedBadgeStyle
			label = "FAILED"
		} else {
			style = successBadgeStyle
			label = "EXITED"
		}
	}
	return style.Render(label)
}

func jobStateToken(state, result, turnState string) string {
	if turnState == "failed" || turnState == "interrupted" {
		return "F"
	}
	switch state {
	case "running":
		if turnState == "complete" {
			return "D"
		}
		return "R"
	case "starting":
		return "S"
	case "exited":
		if result == "failed" {
			return "F"
		}
		return "."
	}
	return "?"
}

func actionButton(name string, selected bool) string {
	style := actionButtonStyle
	if selected {
		style = selectedActionButtonStyle
	}
	return style.Render(name)
}

func humanStartedAt(ts int64) string {
	if ts == 0 {
		return ""
	}
	return humanDuration(int(time.Now().Unix()-ts)) + " ago"
}

func humanDuration(sec int) string {
	if sec < 60 {
		return fmt.Sprintf("%ds", sec)
	}
	if sec < 3600 {
		return fmt.Sprintf("%dm", sec/60)
	}
	if sec < 86400 {
		return fmt.Sprintf("%dh", sec/3600)
	}
	return fmt.Sprintf("%dd", sec/86400)
}

// Keep labels and other externally supplied metadata in a single terminal row.
// Job hit testing depends on one visible row per run. Preserve the stored label.
func singleLine(s string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsControl(r) {
			return ' '
		}
		return r
	}, ansi.Strip(s))
}

func trimMiddle(s string, width int) string {
	s = singleLine(s)
	if width <= 0 {
		return ""
	}
	length := ansi.StringWidth(s)
	if length <= width {
		return s
	}
	if width <= 3 {
		return strings.Repeat(".", width)
	}
	left := width/2 - 1
	right := width - left - 1
	return ansi.Truncate(s, left, "") + "…" + ansi.TruncateLeft(s, length-right, "")
}

func trimRight(s string, width int) string {
	if width <= 0 {
		return ""
	}
	return ansi.Truncate(s, width, "…")
}

func padRight(s string, width int) string {
	if width <= 0 {
		return ""
	}
	current := lipgloss.Width(s)
	if current >= width {
		return trimRight(s, width)
	}
	return s + strings.Repeat(" ", width-current)
}

func panelContentWidth(totalWidth int) int {
	return max(1, totalWidth-4)
}

func panelViewportHeight(totalHeight int) int {
	return max(1, totalHeight-3)
}

func panelBlockWidth(totalWidth int) int {
	return max(1, totalWidth-2)
}

func panelBlockHeight(totalHeight int) int {
	return max(1, totalHeight-2)
}

func clampInt(v, minV, maxV int) int {
	if v < minV {
		return minV
	}
	if v > maxV {
		return maxV
	}
	return v
}

func max(a, b int) int {
	if a > b {
		return a
	}
	return b
}

var (
	colorBg     = lipgloss.Color("#081119")
	colorPanel  = lipgloss.Color("#0F1D2B")
	colorPanel2 = lipgloss.Color("#132638")
	colorBorder = lipgloss.Color("#234159")
	colorText   = lipgloss.Color("#E7F3FF")
	colorMuted  = lipgloss.Color("#7E9AB3")
	colorTeal   = lipgloss.Color("#57D3C4")
	colorBlue   = lipgloss.Color("#63A8FF")
	colorGreen  = lipgloss.Color("#67D46E")
	colorAmber  = lipgloss.Color("#FFBF69")
	colorRed    = lipgloss.Color("#FF6B6B")
	colorPurple = lipgloss.Color("#8FB8FF")

	titleStyle = lipgloss.NewStyle().
			Foreground(colorText).
			Background(colorBlue).
			Padding(0, 1).
			Bold(true)
	boldStyle = lipgloss.NewStyle().
			Foreground(colorText).
			Bold(true)
	mutedStyle = lipgloss.NewStyle().
			Foreground(colorMuted)
	endpointStyle = lipgloss.NewStyle().
			Foreground(colorTeal)
	panelStyle = lipgloss.NewStyle().
			Border(lipgloss.RoundedBorder()).
			BorderForeground(colorBorder).
			Background(colorPanel).
			Padding(0, 1)
	inputPanelStyle  = panelStyle.Copy().BorderForeground(colorTeal)
	stdoutPanelStyle = panelStyle.Copy().BorderForeground(colorBlue)
	stderrPanelStyle = panelStyle.Copy().BorderForeground(colorAmber).Background(colorPanel2)
	footerPanelStyle = panelStyle.Copy().BorderForeground(colorPurple)
	modalStyle       = panelStyle.Copy().
				BorderForeground(colorTeal).
				Background(colorBg).
				Padding(1, 1)
	panelTitleStyle = lipgloss.NewStyle().
			Foreground(colorText).
			Bold(true)
	selectionStyle = lipgloss.NewStyle().
			Foreground(colorBg).
			Background(colorTeal)
	chipStyle = lipgloss.NewStyle().
			Foreground(colorBg).
			Background(colorTeal).
			Padding(0, 1)
	secondaryChipStyle = lipgloss.NewStyle().
				Foreground(colorBg).
				Background(colorBlue).
				Padding(0, 1)
	mutedToggleStyle = lipgloss.NewStyle().
				Foreground(colorMuted).
				Background(colorPanel2).
				Padding(0, 1)
	closeButtonStyle = lipgloss.NewStyle().
				Foreground(colorRed).
				Bold(true)
	successBadgeStyle = lipgloss.NewStyle().
				Foreground(colorBg).
				Background(colorGreen).
				Padding(0, 1)
	failedBadgeStyle = lipgloss.NewStyle().
				Foreground(colorBg).
				Background(colorRed).
				Padding(0, 1)
	runningBadgeStyle = lipgloss.NewStyle().
				Foreground(colorBg).
				Background(colorTeal).
				Padding(0, 1)
	promptLabelStyle = lipgloss.NewStyle().
				Foreground(colorText).
				Background(colorPurple).
				Padding(0, 1)
	actionButtonStyle = lipgloss.NewStyle().
				Foreground(colorText).
				Background(colorPanel2).
				Padding(0, 1)
	selectedActionButtonStyle = lipgloss.NewStyle().
					Foreground(colorBg).
					Background(colorTeal).
					Padding(0, 1).
					Bold(true)
	warningStyle = lipgloss.NewStyle().
			Foreground(colorAmber)
	errorStyle = lipgloss.NewStyle().
			Foreground(colorRed)
	statusMutedStyle = lipgloss.NewStyle().
				Foreground(colorMuted)
	helpStyle = lipgloss.NewStyle().
			Foreground(colorMuted)
	selectedJobStyle = lipgloss.NewStyle().
				Foreground(colorTeal).
				Bold(true)
	selectedFieldStyle = lipgloss.NewStyle().
				Foreground(colorBg).
				Background(colorAmber).
				Padding(0, 1)
	jobStyle = lipgloss.NewStyle().
			Foreground(colorText)
	dividerStyle = lipgloss.NewStyle().
			Foreground(colorBorder)
)
