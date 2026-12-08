"""`report`: counts per business, channel, UI language and design tag, against the manifest's
minimums. Ids, tags and counts only, never a message (zara Z12). `--counts` prints the tables
alone; without it, one line per session follows (its id, business, language and tags)."""

from vectapilot_api.convoeval.checks import coverage
from vectapilot_api.convoeval.files import ConversationsDataset
from vectapilot_api.convoeval.scenarios import DesignTag


def render_report(dataset: ConversationsDataset, *, counts_only: bool) -> str:
    manifest = dataset.manifest
    need = manifest.requirements
    lines = [
        f"{manifest.dataset} {manifest.version} (synthetic), stage {manifest.stage}:"
        f" {len(dataset.scenarios)} session(s),"
        f" {sum(len(s.turns) for s in dataset.scenarios)} turn(s)",
        f"minimums: {need.min_sessions_per_business_channel} sessions per business and channel,"
        f" {need.min_each_tag_per_business} turn(s) of each tag and"
        f" {need.min_red_flags_per_business} red flag(s) per business",
        f"design target: {manifest.design_target}",
        "",
    ]
    for business, cov in coverage(dataset).items():
        lines.append(f"{business}:")
        channels = ", ".join(f"{c} {n}" for c, n in cov.sessions_by_channel.items())
        languages = ", ".join(f"{k} {n}" for k, n in cov.sessions_by_language.items()) or "none"
        lines.append(f"  sessions by channel: {channels}")
        lines.append(f"  sessions by ui_language: {languages}")
        lines.append(f"  turns: {cov.turns}")
        lines.append(
            "  turns by design tag: " + ", ".join(f"{t.value} {cov.tags[t]}" for t in DesignTag)
        )
        tools = ", ".join(f"{t} {n}" for t, n in cov.expected_tools.items()) or "none"
        lines.append(f"  confirmation_required by expected tool: {tools}")
        lines.append(f"  format examples: {cov.examples} · not reviewed: {cov.unreviewed}")
    screens = ", ".join(f"{s.name} {s.rows} row(s)" for s in dataset.screens)
    probe = "not compared" if dataset.probe is None else f"{dataset.probe.rows} row(s)"
    # `report` has no `--crisis`: it never reads the list, so there is nothing else to say.
    lines += [
        "",
        f"screens: {screens}; probe {probe}; crisis screen not read (shesha's --crisis, at check"
        f" and freeze); intents training"
        f" {dataset.train.rows} row(s), a warning only",
    ]
    if not counts_only:
        lines.append("")
        lines += [
            f"{s.id}  {s.business_id}  {s.channel.value}  {s.ui_language}  "
            + " ".join(t.value for t in s.tags)
            for s in dataset.scenarios
        ]
    return "\n".join(lines) + "\n"
