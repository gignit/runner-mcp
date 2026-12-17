package main

import (
	"fmt"
	"github.com/charmbracelet/bubbles/textinput"
	"github.com/charmbracelet/bubbles/viewport"
	tea "github.com/charmbracelet/bubbletea"
	"os"
)

func main() {
	scopeDir, err := os.Getwd()
	if err != nil {
		fmt.Fprintf(os.Stderr, "runner-mcp: failed to get cwd: %v\n", err)
		os.Exit(1)
	}

	corePath, err := findCorePath()
	if err != nil {
		fmt.Fprintf(os.Stderr, "runner-mcp: %v\n", err)
		os.Exit(1)
	}

	m := newModel(scopeDir, corePath)
	p := tea.NewProgram(m, tea.WithAltScreen(), tea.WithMouseCellMotion())
	if _, err := p.Run(); err != nil {
		fmt.Fprintf(os.Stderr, "runner-mcp: %v\n", err)
		os.Exit(1)
	}
}

func newModel(scopeDir, corePath string) model {
	prompt := textinput.New()
	prompt.Prompt = "› "
	prompt.CharLimit = 0
	prompt.Focus()

	jobsVP := viewport.New(0, 0)
	inputVP := viewport.New(0, 0)
	stdoutVP := viewport.New(0, 0)
	stderrVP := viewport.New(0, 0)
	modalVP := viewport.New(0, 0)

	m := model{
		runner: runnerClient{
			corePath: corePath,
		},
		scopeDir:         scopeDir,
		inputVisible:     false,
		stdoutVisible:    true,
		stderrVisible:    true,
		outputSplit:      0.58,
		stdoutFollow:     true,
		stderrFollow:     true,
		jobsVP:           jobsVP,
		inputVP:          inputVP,
		stdoutVP:         stdoutVP,
		stderrVP:         stderrVP,
		modalVP:          modalVP,
		prompt:           prompt,
		actions:          buildActions(),
		focus:            focusPrompt,
		statusText:       "Loading runner jobs…",
		listInFlight:     true, // Init issues the first loadJobsCmd
		selectedIdx:      -1,
		autoMode:         true,
		knownRunIDs:      make(map[string]struct{}),
		jobsPinnedBottom: true,
	}
	m.syncPromptMeta()
	return m
}
