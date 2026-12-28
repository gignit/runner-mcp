package main

import (
	"context"
	"github.com/charmbracelet/bubbles/textinput"
	"github.com/charmbracelet/bubbles/viewport"
	"time"
)

type runnerClient struct {
	waitCtx  context.Context
	corePath string
}

type sshTarget struct {
	Alias string `json:"alias"`
	Cwd   string `json:"cwd"`
}

type runSummary struct {
	Remote          sshTarget `json:"remote"`
	RestartCount    int       `json:"restartCount"`
	RunID           string    `json:"runId"`
	Name            string    `json:"name"`
	State           string    `json:"state"`
	Result          string    `json:"result"`
	DurationSec     int       `json:"durationSec"`
	StartedAt       int64     `json:"startedAt"`
	ExitCode        int       `json:"exitCode"`
	PID             int       `json:"pid"`
	RunRoot         string    `json:"runRoot"`
	RemoteSession   bool      `json:"remoteSession"`
	RemoteRunnerDir string    `json:"remoteRunnerDir"`
	Cwd             string    `json:"cwd"`
	Description     string    `json:"description"`
	LastLine        string    `json:"lastLine"`
	LastLineAgeSec  int       `json:"lastLineAgeSec"`
	StderrCount     int       `json:"stderrCount"`
	Endpoints       []string  `json:"endpoints"`
	Agent           runAgent  `json:"agent"`
}

// runAgent is the sub-agent block of a `runner list` entry. TurnState is the
// turn's outcome ("running", "complete", "interrupted", "failed"), which can
// be final while State still says the backend process is running.
type runAgent struct {
	Runtime string `json:"runtime"`
	Turn    int    `json:"turn"`
	Stalled bool   `json:"stalled"`
	IdleSec int    `json:"idleSec"`

	TurnState string `json:"turnState"`
}

// runMeta is the subset of a run's meta.json the TUI cares about for the
// Input panel. The full file (written by core/runner_core.py) has many more
// fields; encoding/json ignores the ones we don't declare.
type runMeta struct {
	Cmd          string `json:"cmd"`
	AgentRuntime string `json:"agentRuntime"`
}

type appAction struct {
	Name           string
	Command        string
	PromptLabel    string
	Placeholder    string
	Description    string
	Warning        string
	NeedsPrompt    bool
	NeedsSelection bool
	Fields         []fieldSpec
}

type fieldKind int

const (
	fieldText fieldKind = iota
	fieldEnum
)

type fieldSpec struct {
	Name        string
	Label       string
	Kind        fieldKind
	Required    bool
	Placeholder string
	Default     string
	Options     []string
}

type commandField struct {
	spec      fieldSpec
	input     textinput.Model
	enumIndex int
}

type rect struct {
	x int
	y int
	w int
	h int
}

func (r rect) contains(x, y int) bool {
	return x >= r.x && x < r.x+r.w && y >= r.y && y < r.y+r.h
}

type listMsg struct {
	jobs []runSummary
	err  error
}

type logsMsg struct {
	runID  string
	stdout string
	stderr string
	err    error
}

type actionMsg struct {
	waitAfterStart bool
	waitCtx        context.Context
	selected       *runSummary
	name           string
	raw            string
	runID          string
	statusMsg      string
	filter         *grepFilter
	filterName     string
	err            error
}

type grepFilter struct {
	pattern       string
	stdout        string
	stderr        string
	totalMatches  int
	stdoutMatches int
	stderrMatches int
	truncated     bool
}

type grepResponse struct {
	Error string `json:"error"`

	Pattern      string      `json:"pattern"`
	Matches      []grepMatch `json:"matches"`
	TotalMatches int         `json:"totalMatches"`
	Truncated    bool        `json:"truncated"`
}

type grepMatch struct {
	Turn int `json:"turn"`

	Stream  string `json:"stream"`
	LineNo  int    `json:"lineNo"`
	Line    string `json:"line"`
	Context struct {
		Before []string `json:"before"`
		After  []string `json:"after"`
	} `json:"context"`
}

type tickMsg time.Time

type paneFocus int

const (
	focusJobs paneFocus = iota
	focusInput
	focusStdout
	focusStderr
	focusPrompt
	focusModal
)

// headerButton is a clickable panel-toggle target in the header button bar.
type headerButton struct {
	name string
	rect rect
}

type model struct {
	runner   runnerClient
	scopeDir string

	width  int
	height int

	jobs        []runSummary
	selectedIdx int
	selectedID  string
	autoMode    bool
	knownRunIDs map[string]struct{}
	runIDsReady bool

	// listInFlight guards against stacking `runner list` subprocesses.
	// A list can take longer than one tick (it shells out to python3 and
	// scans every run dir), so ticks must not spawn a new one until the
	// previous listMsg lands -- otherwise processes pile up without bound.
	listInFlight bool

	stdoutContent string
	stderrContent string
	inputContent  string
	fullStdout    string
	fullStderr    string
	filterActive  bool
	filterTitle   string
	inputVisible  bool
	stdoutVisible bool
	stderrVisible bool
	outputSplit   float64
	stdoutFollow  bool
	stderrFollow  bool

	jobsVP   viewport.Model
	inputVP  viewport.Model
	stdoutVP viewport.Model
	stderrVP viewport.Model
	modalVP  viewport.Model

	prompt      textinput.Model
	actions     []appAction
	actionIdx   int
	commandMode bool
	fields      []commandField
	fieldIdx    int
	focus       paneFocus
	busy        bool
	busyAction  string
	cancelWait  context.CancelFunc

	statusText string
	statusErr  bool
	modalOpen  bool
	modalTitle string

	jobsRect    rect
	inputRect   rect
	stdoutRect  rect
	stderrRect  rect
	promptRect  rect
	dividerRect rect
	actionRects []rect

	// headerButtons are the clickable panel-toggle targets rendered in the
	// header button bar. inputCloseRect/stdoutCloseRect/stderrCloseRect are
	// the [x] close buttons inside each panel title. All are recomputed on
	// every render so mouse hit-testing stays in sync with what's drawn.
	headerButtons   []headerButton
	inputCloseRect  rect
	stdoutCloseRect rect
	stderrCloseRect rect

	draggingDivider  bool
	jobsPinnedBottom bool

	// Drag-to-select-and-copy state. While selecting is true, the user is
	// dragging across selectPane; anchor is the press point and end tracks the
	// current cursor. Line/col are indices into the pane's wrapped viewport
	// content (the same lines the viewport splits on).
	selecting     bool
	selectPane    paneFocus
	selAnchorLine int
	selAnchorCol  int
	selEndLine    int
	selEndCol     int
}
