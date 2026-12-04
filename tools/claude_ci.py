"""Claude Code runner and its MCP bridge to the leased job shell."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


TOOL_NAME = "job_shell"
MCP_NAME = "fone_job"
COMMAND_SCHEMA = {
    "type": "object",
    "properties": {"command": {"type": "string", "description": "Bash command in the job workspace"}},
    "required": ["command"],
    "additionalProperties": False,
}
REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["passed", "failed", "inconclusive"]},
        "report": {"type": "string"},
    },
    "required": ["verdict", "report"],
    "additionalProperties": False,
}


def command_line(binary, path, ssh, timeout, max_turns):
    mcp = {"mcpServers": {MCP_NAME: {
        "command": sys.executable,
        "args": [str(Path(__file__).resolve()), str(timeout), *ssh],
    }}}
    system_prompt = (
        "Use mcp__fone_job__job_shell for every command and file operation in the leased "
        "job workspace. This tool runs Bash from the checkout root and returns its exit "
        "status and output. Resolve paths in the skill relative to "
        ".agents/skills/flipperone-context in that checkout.\n\n"
        + (path / "skills/flipperone-context/SKILL.md").read_text()
    )
    return [
        binary, "--print", "--output-format", "json", "--json-schema", json.dumps(REPORT_SCHEMA),
        "--no-session-persistence", "--setting-sources", "", "--max-turns", str(max_turns),
        "--tools", "", "--permission-mode", "dontAsk",
        "--allowedTools", f"mcp__{MCP_NAME}__{TOOL_NAME}",
        "--strict-mcp-config", "--mcp-config", json.dumps(mcp),
        "--append-system-prompt", system_prompt,
    ]


async def run_claude(args, prompt, env, ssh, max_turns, stop_process):
    with prompt.open("rb") as command_input:
        process = await asyncio.create_subprocess_exec(
            *command_line(args.claude, prompt.parent, ssh, args.timeout, max_turns),
            stdin=command_input, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            cwd=prompt.parent, env=env, start_new_session=True,
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), args.timeout)
        finally:
            await stop_process(process)
    if len(output) > 1024 * 1024:
        return process.returncode, {}
    try:
        result = json.loads(output)
    except (ValueError, UnicodeError):
        result = {}
    return process.returncode, result if isinstance(result, dict) else {}


def shell_result(ssh, command, timeout):
    # The job already journals full command output. Bound the text sent to Claude.
    with tempfile.TemporaryFile() as output:
        try:
            status = subprocess.run(
                [*ssh, command], stdin=subprocess.DEVNULL, stdout=output,
                stderr=subprocess.STDOUT, timeout=timeout, check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            return {"content": [{"type": "text", "text": "Job command timed out."}], "isError": True}
        output.seek(0)
        data = output.read(48 * 1024 + 1)
    text = data[:48 * 1024].decode(errors="replace")
    if len(data) > 48 * 1024:
        text += "\n[Output truncated; see the job execution journal.]"
    return {"content": [{"type": "text", "text": f"Exit status: {status}\n{text}"}], "isError": status != 0}


def serve_shell(timeout, ssh):
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        method = message.get("method")
        params = message.get("params", {})
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            reply["result"] = {
                "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                "serverInfo": {"name": MCP_NAME, "version": "1.0.0"},
            }
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": [{
                "name": TOOL_NAME,
                "description": "Run Bash inside the leased Flipper One job container.",
                "inputSchema": COMMAND_SCHEMA,
            }]}
        elif method == "tools/call" and params.get("name") == TOOL_NAME:
            command = params.get("arguments", {}).get("command")
            if isinstance(command, str) and command.strip() and "\0" not in command:
                reply["result"] = shell_result(ssh, command, timeout)
            else:
                reply["error"] = {"code": -32602, "message": "Expected a nonempty command."}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found."}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve_shell(int(sys.argv[1]), sys.argv[2:])
