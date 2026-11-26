"""Terminal channel (Rich): notifications and the approval prompt."""
from __future__ import annotations

import getpass
import json

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt

from .base import Abort, Message


FOOTER = {"A1": "Nothing has been changed yet.", "A2": "Nothing leaves this machine before the PR approval.",
          "A3": "Nothing has been pushed yet.", "A4": "Nothing has been deleted yet."}


def _style_diff(line: str) -> str:
    line = line.replace("[", "\\[")
    if line.startswith("+") and not line.startswith("+++"):
        return f"[green]{line}[/]"
    if line.startswith("-") and not line.startswith("---"):
        return f"[red]{line}[/]"
    return line


class CliChannel:
    def __init__(self, console: Console | None = None):
        self.console = console or Console()

    def notify(self, message: Message) -> None:
        if message.level == "alert":
            self.console.print(Panel(message.body or "", title=f"[bold red]{message.title}[/]", border_style="red"))
        else:
            self.console.print(f"[cyan]{message.title}[/]" + (f"\n  {message.body}" if message.body else ""))

    def show_request(self, req: dict) -> None:
        style = "red" if req["alert"] else "yellow"
        lines = [f"[bold]{req['headline']}[/]   priority {req['priority']}   proposal {req['proposal_id']}",
                 f"Experiment {req['experiment_id']} ({req['experiment_name']}), feature {req['feature_name']}, "
                 f"environment {req['environment_id']}", ""]
        lines += req["evidence_lines"]
        lines += ["", "[bold]Plan (exactly what will run once you approve):[/]"]
        for s in req["steps"]:
            tag = "reversible" if s["reversible"] else "[red]IRREVERSIBLE[/]"
            sim = " [magenta]SIMULATED (dummy experiment, no Flagsmith call)[/]" if s["simulated"] else ""
            lines.append(f"  {s['n']}. {s['text']}  [{tag}]{sim}")
            if s.get("tool"):
                note = "" if s.get("executed") else "  [bold yellow]NOT EXECUTED (dry run)[/]"
                lines.append(f"       {s['tool']}({json.dumps(s.get('args'), default=str)}){note}")
        if req["choose_required"]:
            lines += ["", f"[bold]Several variations qualify: {', '.join(req['candidates'])}. You must choose one.[/]"]
        if req.get("diff"):
            lines += ["", "[bold]Diff (exactly what the pull request will contain):[/]", *[_style_diff(l) for l in req["diff"].splitlines()[:200]]]
        lines += ["", f"Evidence {req['evidence_hash'][:16]}...   Mode: {req['mode']}   " + FOOTER[req["gate"]]]
        self.console.print(Panel("\n".join(lines), title=f"Approval {req['gate']}", border_style=style))

    def ask(self, request: dict) -> dict:
        self.show_request(request)
        try:
            who = Prompt.ask("Reviewer name", default=getpass.getuser(), console=self.console)
            choice = Prompt.ask("Decision", choices=["approve", "reject", "defer"], default="defer", console=self.console)
            d = {"proposal_id": request["proposal_id"], "gate": request["gate"], "decision": choice,
                 "actor": f"human:{who}", "evidence_hash": request["evidence_hash"], "chosen_variation": None,
                 "typed_phrase": None, "plan_hash": None, "comment": None}
            if choice == "approve":
                cands = request["candidates"]
                d["chosen_variation"] = (Prompt.ask("Which variation", choices=cands, console=self.console)
                                         if request["choose_required"] else cands[0])
                d["plan_hash"] = request["plan_hashes"][d["chosen_variation"]]
                if request.get("typed_phrase"):
                    d["typed_phrase"] = Prompt.ask(f"This is irreversible. Type [bold]{request['typed_phrase']}[/] to confirm",
                                                   console=self.console)
            else:
                d["comment"] = Prompt.ask("Comment (optional)", default="", console=self.console) or None
            return d
        except (KeyboardInterrupt, EOFError) as e:
            raise Abort("prompt closed") from e

    # ---------------------------------------------------------------- setup / broker (I2)
    def ask_secret(self, prompt: str) -> str:
        """Hidden input for a credential. Never echoed, never logged, never defaulted.

        Used by `guardian setup` and by the credential broker's lazy prompt (plan section 7.2).
        An empty answer means "skip", which the broker turns into fail-closed behaviour.
        """
        self.console.print(f"[cyan]{prompt}[/]")
        try:
            return getpass.getpass("  (input hidden): ")
        except (KeyboardInterrupt, EOFError) as e:
            raise Abort("secret prompt closed") from e

    def ask_text(self, prompt: str, default: str = "") -> str:
        try:
            return Prompt.ask(prompt, default=default, console=self.console)
        except (KeyboardInterrupt, EOFError) as e:
            raise Abort("prompt closed") from e

    def ask_choice(self, prompt: str, choices: list[str], default: str | None = None) -> str:
        try:
            return Prompt.ask(prompt, choices=choices, default=default or choices[0], console=self.console)
        except (KeyboardInterrupt, EOFError) as e:
            raise Abort("prompt closed") from e

    def confirm(self, prompt: str, default: bool = False) -> bool:
        """Defaults to NO.

        A bare Enter must never grant anything. With `default=True` here, pressing Enter at
        "Allow writes to Production?" would have allowed production, and at "Add the Slack
        channel?" would have added Slack - both the opposite of what the plan requires
        ("unticked by default", "off by default"). Callers that want an opt-out prompt pass
        default=True explicitly.
        """
        try:
            return Confirm.ask(prompt, console=self.console, default=default)
        except (KeyboardInterrupt, EOFError) as e:
            raise Abort("prompt closed") from e
