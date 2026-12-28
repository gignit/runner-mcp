package main

func buildActions() []appAction {
	return []appAction{
		{
			Name:           "grep",
			Command:        "grep",
			PromptLabel:    "Regex",
			Placeholder:    "panic|FAIL|ready",
			Description:    "Search the selected run's stdout and stderr with " + prefix + "_grep.",
			NeedsPrompt:    true,
			NeedsSelection: true,
			Fields: []fieldSpec{
				textField("pattern", "Pattern", true, "panic|FAIL|ready"),
				enumField("stream", "Stream", false, "both", "both", "stdout", "stderr"),
				textDefaultField("before", "Before", false, "0", "lines before each match"),
				textDefaultField("after", "After", false, "0", "lines after each match"),
				textDefaultField("limit", "Limit", false, "200", "max matches"),
				enumField("ignoreCase", "Ignore Case", false, "false", "false", "true"),
				enumField("allTurns", "All agent turns", false, "false", "false", "true"),
			},
		},
		{
			Name:           "status",
			Command:        "status",
			PromptLabel:    "Optional grep",
			Placeholder:    "leave blank for a plain status snapshot",
			Description:    "Fetch a structured " + prefix + "_status snapshot. Optional prompt becomes an embedded grep.",
			NeedsSelection: true,
			Fields: []fieldSpec{
				textField("grep", "Grep", false, "optional regex"),
				enumField("grepStream", "Grep Stream", false, "both", "both", "stdout", "stderr"),
				enumField("wait", "Wait", false, "false", "false", "true"),
			},
		},
		{
			Name:           "wait-for",
			Command:        "wait-for",
			PromptLabel:    "Ready regex",
			Placeholder:    "listening on|ready in|startup complete",
			Description:    "Block until the selected run emits a matching log line.",
			NeedsPrompt:    true,
			NeedsSelection: true,
			Fields: []fieldSpec{
				textField("pattern", "Pattern", true, "listening on|ready in|startup complete"),
				enumField("stream", "Stream", false, "both", "both", "stdout", "stderr"),
				enumField("ignoreCase", "Ignore Case", false, "false", "false", "true"),
			},
		},
		{
			Name:        "start",
			Command:     "start",
			PromptLabel: "Command",
			Placeholder: "go test ./... or npm run dev",
			Description: "Start in the current directory or specify an SSH alias and a directory on that host.",
			Warning:     "⚠ Starting a job changes runner state and may alter what another agent sees in the project.",
			NeedsPrompt: true,
			Fields: []fieldSpec{
				textField("cmd", "Command", true, "go test ./... or npm run dev"),
				textField("name", "Name", false, "optional run name"),
				textField("description", "Description", false, "optional description"),
				textField("remoteHost", "SSH host", false, "optional configured SSH alias"),
				textField("remoteCwd", "SSH directory", false, "default login directory"),
				enumField("blocking", "Blocking", false, "false", "false", "true"),
				enumField("bypassSanityFilter", "Bypass sanity filter", false, "false", "false", "true"),
			},
		},
		{
			Name:           "restart",
			Command:        "restart",
			PromptLabel:    "No prompt needed",
			Placeholder:    "press Enter to restart the selected run",
			Description:    "Kill and respawn the selected run under the same runId.",
			Warning:        "⚠ Restart mutates the selected run and can invalidate another agent's assumptions about its process state.",
			NeedsSelection: true,
			Fields:         []fieldSpec{},
		},
		{
			Name:           "kill",
			Command:        "kill",
			PromptLabel:    "No prompt needed",
			Placeholder:    "press Enter to kill the selected run",
			Description:    "Send SIGKILL to the selected run's process group.",
			Warning:        "⚠ Kill interrupts the selected run immediately and can confuse an agent expecting it to keep running.",
			NeedsSelection: true,
			Fields:         []fieldSpec{},
		},
		{
			Name:        "purge",
			Command:     "purge",
			PromptLabel: "Filter",
			Placeholder: "success, failed, olderThan=3600, runId=<id>, or blank",
			Description: "Remove terminal run directories in this project scope, optionally filtered by result, age, or an explicit runId.",
			Warning:     "⚠ Bulk purge clears local history and references. All non-Git folders share history. A run ID deletes that run.",
			Fields: []fieldSpec{
				enumField("mode", "Mode", false, "terminal", "terminal", "success", "failed", "older-than", "run-id"),
				textField("value", "Value", false, "seconds for older-than, runId for run-id"),
			},
		},
	}
}

func textField(name, label string, required bool, placeholder string) fieldSpec {
	return fieldSpec{Name: name, Label: label, Kind: fieldText, Required: required, Placeholder: placeholder}
}

func textDefaultField(name, label string, required bool, defaultValue, placeholder string) fieldSpec {
	return fieldSpec{Name: name, Label: label, Kind: fieldText, Required: required, Default: defaultValue, Placeholder: placeholder}
}

func enumField(name, label string, required bool, defaultValue string, options ...string) fieldSpec {
	return fieldSpec{Name: name, Label: label, Kind: fieldEnum, Required: required, Default: defaultValue, Options: options}
}
