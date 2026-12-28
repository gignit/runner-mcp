"""Publish only documented commands. Types, choices and required inputs come from the CLI."""

import json
from pathlib import Path

from core.cli import command_tree
from lib import agents

from core.identity import AGENT, PREFIX, guidance

HELP = json.loads(guidance(Path(__file__).with_name("tool_help.json").read_text(encoding="utf-8")))
_, COMMANDS = command_tree()


def describe(name):
    command = "agent" if name == AGENT else name.removeprefix(PREFIX + "_").replace("_", "-")
    description, hints = HELP[name]
    fields, options, required = {}, {}, []
    for action in COMMANDS[command]._actions:
        flag = action.option_strings[0]
        if action.dest in ("help", "pretty") or flag in ("--no-blocking", "--no-wait"):
            continue
        first, *tail = flag[2:].split("-")
        key = first + "".join(word.capitalize() for word in tail)
        kind = "boolean" if action.nargs == 0 else "integer" if action.type is int else "string"
        field = {"type": kind}
        if key == "bypassSanityFilter":
            field["default"] = action.default
        if key in hints:
            field["description"] = hints[key]
        if action.choices:
            field["enum"] = list(action.choices)
        if action.required:
            required.append(key)
        fields[key], options[key] = field, flag
    if command == "agent":
        fields["listModels"] = dict(type="boolean", description=hints["listModels"])
        fields["agent"].update(enum=agents.available(), description=agents.description())
    schema = dict(type="object", properties=fields, required=required, additionalProperties=False)
    return dict(name=name, description=description, inputSchema=schema), command, options


CATALOG = {name: describe(name) for name in HELP}


def arguments(name, values):
    if not isinstance(values, dict):
        raise ValueError("Expected an object of tool arguments")
    tool, command, options = CATALOG[name]
    schema = tool["inputSchema"]
    missing = set(schema["required"]) - values.keys()
    if missing:
        raise ValueError(f"Missing required fields: {sorted(missing)}")
    args = [command]
    for key, value in values.items():
        field = schema["properties"].get(key)
        # JSON Schema integers include numbers such as 1.0.
        if field and field["type"] == "integer" and isinstance(value, float) and value.is_integer():
            value = int(value)
        if not field or type(value) is not {"integer": int, "string": str, "boolean": bool}[field["type"]]:
            raise ValueError(f"Unknown field or wrong type: {key}")
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError(f"{key} contains a NUL character")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError(f"{key} contains invalid Unicode") from exc
        if key in schema["required"] and value == "":
            raise ValueError(f"{key} is required")
        if "enum" in field and value not in field["enum"]:
            raise ValueError(f"Invalid {key}, expected one of {field['enum']}")
        if key == "listModels":
            if value:
                if values.keys() - {"agent", key}:
                    raise ValueError("listModels accepts only an optional agent")
                args[0] = "models"
        elif type(value) is bool:
            if value:
                args.append(options[key])
            elif key in ("blocking", "wait"):
                args.append("--no-" + key)
        else:
            args.append(f"{options[key]}={value}")
    return args
