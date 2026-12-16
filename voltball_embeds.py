"""
voltball_embeds.py
--------------------
Broadcast-style embeds for match results and standings. Kept separate
from voltball_cog.py so the same builders serve both the weekly
auto-post and the on-demand /voltball_standings command without
duplicating formatting logic.
"""

import discord
from voltball_engine import tempo_label

QUARTER_EMOJI = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]


def _coach_label(hero_type: str | None) -> str:
    """'No Coach' for a Hero-less team — same label used site-wide (website + Discord)."""
    return hero_type if hero_type else "No Coach"


def _tempo_display(lineup: dict) -> str:
    """'6.5 (Standard)' — numeric value plus human bucket, defaulting for pre-Tempo rows."""
    t = lineup.get("tempo", 5.5)
    return f"{t:g} ({tempo_label(t)})"


def _record_str(team_id, standings_lookup: dict) -> str:
    """'(3-1)' next to a team's name -- omitted (not '(0-0)') if this team has no
    standings row yet, e.g. Week 1 before anything's been played."""
    row = standings_lookup.get(team_id) if standings_lookup else None
    if not row:
        return ""
    return f" ({row['wins']}-{row['losses']})"


def build_kickoff_embed(team_a_name: str, team_b_name: str, week: int, is_playoff: bool, link: str,
                          condition: dict | None = None, playoff_label: str | None = None) -> discord.Embed:
    """
    Posted once this match's broadcast slot actually arrives (see the
    `post_ready_kickoffs` loop in voltball_cog.py) -- matches are
    staggered across the day now rather than all starting ~5 minutes
    after resolution, so this can't fire immediately at resolution time
    the way it used to; it's timed so the "kicks off in 5 minutes" line
    below is still true the moment it posts. The site gates on the same
    `playback_starts_at` timestamp stored on the match row, so everyone
    who clicks in from here sees the same beats land at the same time,
    not a private replay per viewer.
    """
    # playoff_label: e.g. "🏆 PLAYOFF QUARTERFINAL" or "🎗️ CONSOLATION
    # FINAL" (voltball_playoffs.match_label); plain playoff title if None.
    title_prefix = playoff_label or ("🏆 PLAYOFF MATCH" if is_playoff else "🏈 Voltball")
    embed = discord.Embed(
        title=f"{title_prefix}: {team_a_name} vs {team_b_name}",
        description=(
            f"**{team_a_name}** vs **{team_b_name}** kicks off in 5 minutes.\n\n"
            + (f"{condition['emoji']} Playing in **{condition['name']}**.\n\n"
               if condition and condition.get("effects") else "")
            + f"[▶ Watch Live]({link})"
        ),
        color=discord.Color.gold() if is_playoff else discord.Color.blue(),
    )
    embed.set_footer(text=f"Week {week}")
    return embed


def build_recap_post_embed(recap: dict, team_a_name: str, team_b_name: str,
                             team_a_score: float, team_b_score: float,
                             week: int, is_playoff: bool, replay_link: str,
                             playoff_label: str | None = None) -> discord.Embed:
    """
    Posted once the site's live playback would have finished (see the
    `post_ready_recaps` loop in voltball_cog.py) -- the "after the game"
    post, distinct from the "kicks off in 5" one above. Uses the same
    `recap` dict build_recap() computed at resolution time, so this text
    can never disagree with what the site's own recap panel shows.
    """
    title_prefix = playoff_label or ("🏆 PLAYOFF FINAL" if is_playoff else "🏈 Final")
    # Bold the winner's name+score only, not the loser's -- a plain tie
    # (both plain) is defensive only; Nine Lives correction means ties
    # shouldn't actually reach this embed in practice.
    if team_a_score > team_b_score:
        score_line = f"**{team_a_name} {team_a_score}** — {team_b_score} {team_b_name}"
    elif team_b_score > team_a_score:
        score_line = f"{team_a_name} {team_a_score} — **{team_b_score} {team_b_name}**"
    else:
        score_line = f"{team_a_name} {team_a_score} — {team_b_score} {team_b_name}"
    embed = discord.Embed(
        title=f"{title_prefix}: {team_a_name} vs {team_b_name}",
        description=(
            f"{score_line}\n\n"
            f"{recap['recap_text']}\n\n"
            f"[⏮ Watch Replay]({replay_link})"
        ),
        color=discord.Color.gold() if is_playoff else discord.Color.blue(),
    )
    embed.set_footer(text=f"Week {week}")
    return embed


def build_match_embed(result: dict, week: int, is_playoff: bool = False) -> discord.Embed:
    """
    Broadcast-style embed for a single resolved match: final score,
    quarter-by-quarter progression, and a condensed highlight reel pulled
    from the match log (random events + coach signature plays only —
    the routine per-quarter running-total lines are left out here since
    the full log_text is still available via the match record if someone
    wants the play-by-play).
    """
    team_a, team_b = result["team_a"], result["team_b"]
    score_a, score_b = result["score_a"], result["score_b"]
    winner = result["winner"]

    title_prefix = "🏆 PLAYOFF MATCH" if is_playoff else "🏈 Voltball"
    embed = discord.Embed(
        title=f"{title_prefix} — Week {week}",
        description=f"**{team_a} {score_a} — {score_b} {team_b}**\n🏆 **{winner}** wins!",
        color=discord.Color.gold() if is_playoff else discord.Color.blue(),
    )

    quarter_lines = []
    for q in result["quarters"]:
        emoji = QUARTER_EMOJI[q["quarter"] - 1] if q["quarter"] <= 4 else f"Q{q['quarter']}"
        quarter_lines.append(f"{emoji} {q['team_a_voltage']} — {q['team_b_voltage']}")
    embed.add_field(name="Quarter-by-Quarter", value="\n".join(quarter_lines), inline=True)

    highlights = [
        line.strip() for line in result["log"]
        if any(marker in line for marker in ["⚡", "❄️", "🎭", "📈", "🛑", "🥊", "🦸", "📋", "🤕", "🐊", "TIE"])
    ]
    if highlights:
        # Cap length so one wild match doesn't blow past Discord's field limit
        highlight_text = "\n".join(highlights[:10])
        if len(highlight_text) > 1000:
            highlight_text = highlight_text[:1000] + "\n…"
        embed.add_field(name="Highlights", value=highlight_text, inline=False)

    return embed


POSITION_ORDER = ["QB", "Striker", "Mid", "Guard"]


def _format_roster_names(lineup: dict) -> str:
    """Formats a lineup's assignments as 'Striker: name, name, name' lines."""
    lines = []
    for pos in POSITION_ORDER:
        entries = lineup["assignments"].get(pos, [])
        names = [e["name"] if isinstance(e, dict) else str(e) for e in entries]
        lines.append(f"**{pos}:** {', '.join(names) if names else '—'}")
    return "\n".join(lines)


def build_lineups_embed(season: dict, week: int, week_lineups: list[dict]) -> discord.Embed:
    """
    Public scouting report — every team's formation and roster for the
    current week, visible to the whole server as soon as it's submitted
    (not hidden until matches resolve). Teams that haven't set a lineup
    yet still show up, flagged as pending.

    Discord hard-caps embeds at 25 fields, and this adds one field per
    team — capped at MAX_FIELDS with a "+N more, see the site" note if
    exceeded, rather than letting a big season silently throw a Discord
    API error. scout.html has no such limit, so it stays the authoritative
    full list regardless of season size; this command is a quick-glance
    convenience, not the only place to check.
    """
    MAX_FIELDS = 24  # leaves room for the "+N more" field itself

    embed = discord.Embed(
        title=f"📋 Week {week} Lineups — {season['name']}",
        description="Every coach's formation and roster this week — set before the deadline, visible the moment it's locked in.",
        color=discord.Color.blurple(),
    )

    shown, overflow = week_lineups[:MAX_FIELDS], week_lineups[MAX_FIELDS:]

    for entry in shown:
        lineup = entry["lineup"]
        coach = _coach_label(entry["hero_type"])
        if entry.get("is_cpu"):
            embed.add_field(name=f"🤖 {entry['team_name']} ({coach})", value="*CPU team — fields a fresh random roster at resolution time.*", inline=False)
            continue
        if not lineup:
            embed.add_field(name=f"⏳ {entry['team_name']} ({coach})", value="*No lineup submitted yet.*", inline=False)
            continue
        tempo = _tempo_display(lineup)
        embed.add_field(
            name=f"🏈 {entry['team_name']} ({coach}) — {lineup['formation']} / {tempo}",
            value=_format_roster_names(lineup),
            inline=False,
        )

    if overflow:
        embed.add_field(
            name=f"+ {len(overflow)} more team{'s' if len(overflow) > 1 else ''}",
            value="See the full breakdown on Scout — no size limit there.",
            inline=False,
        )

    return embed


def build_matchup_preview_embed(season: dict, week: int, pairings: list[dict],
                                  team_lookup: dict, match_time_lookup: dict | None = None,
                                  standings_lookup: dict | None = None, round_label: str | None = None,
                                  condition: dict | None = None,
                                  bracket_lookup: dict | None = None) -> discord.Embed:
    """
    "This Week's Matchups" — posted automatically once the weekly
    deadline passes and lineups lock, BEFORE match results are resolved.
    Just the matchup grid: who's facing who, when, and each team's
    current record. Formation/tempo used to be shown here too, but
    that's already on each match's own card on the site (results.html)
    once it airs — repeating it in the pre-game announcement was
    duplicate information, and dropping it means this scales past
    Discord's 25-field embed cap without needing a cutoff, since it's
    plain text lines now rather than one field per pairing.

    team_lookup: {team_id: team_row}
    match_time_lookup: {(team_a_id, team_b_id): "8:00 AM" or None} --
    already-formatted local time strings (see _fmt_kickoff_time in
    voltball_cog.py); this function does no timezone math itself. A
    pairing missing here or mapped to None (e.g. a forfeit/bye with no
    real broadcast slot) just omits the time rather than showing a
    misleading "TBD".
    standings_lookup: {team_id: standings_row} -- optional; when given,
    each team's current W-L shows next to their name. None/missing for
    a team (e.g. Week 1, before anything's been played) just omits it
    rather than showing a misleading "(0-0)".
    round_label: e.g. "Playoff Quarterfinals + Consolation Bracket" for a
    playoff week, None for a regular-season week — swaps the title so a
    playoff round reads as the occasion it is, not just "Week 17."
    bracket_lookup: {team_id: ("title"|"consolation", seed)} -- playoff
    weeks only. Splits the games into a Playoffs field and a Consolation
    Bracket field and shows each team's seed instead of its record.
    """
    standings_lookup = standings_lookup or {}
    match_time_lookup = match_time_lookup or {}
    title = f"🏆 {round_label}" if round_label else f"⚔️ Week {week} Matchups"
    embed = discord.Embed(
        title=title,
        description="Lineups are locked — here's who's facing who.",
        color=discord.Color.gold() if round_label else discord.Color.orange(),
    )

    groups = {}  # field name -> lines, in insertion order
    for pairing in pairings:
        team_a = team_lookup[pairing["team_a_id"]]
        team_b = team_lookup[pairing["team_b_id"]]
        field_name = "Matchups"
        if bracket_lookup and pairing["team_a_id"] in bracket_lookup:
            bracket, seed_a = bracket_lookup[pairing["team_a_id"]]
            seed_b = (bracket_lookup.get(pairing["team_b_id"]) or (None, None))[1]
            field_name = "🎗️ Consolation Bracket" if bracket == "consolation" else "🏆 Playoffs"
            record_a = f" (#{seed_a})" if seed_a else ""
            record_b = f" (#{seed_b})" if seed_b else ""
        else:
            record_a = _record_str(pairing["team_a_id"], standings_lookup)
            record_b = _record_str(pairing["team_b_id"], standings_lookup)
        kickoff_time = match_time_lookup.get((pairing["team_a_id"], pairing["team_b_id"]))
        time_suffix = f"  —  🕒 {kickoff_time}" if kickoff_time else ""
        groups.setdefault(field_name, []).append(
            f"**{team_a['team_name']}**{record_a}  vs  **{team_b['team_name']}**{record_b}{time_suffix}")

    for field_name in sorted(groups, key=lambda n: 1 if "Consolation" in n else 0):
        embed.add_field(name=field_name, value="\n\n".join(groups[field_name]), inline=False)
    # condition: this week's match-day condition (voltball_conditions),
    # shown so coaches can pick a formation/Tempo that suits it.
    if condition:
        from voltball_conditions import condition_line
        embed.add_field(name="Match-Day Condition", value=condition_line(condition), inline=False)
    return embed


def build_champion_embed(season: dict, champion_name: str) -> discord.Embed:
    """
    Posted once, the moment the championship game resolves — distinct
    from the routine weekly standings post, since "we just crowned a
    champion" deserves its own announcement, not just another line in
    an ordinary-looking standings table that happens to be the last one.
    """
    embed = discord.Embed(
        title=f"🏆 {season['name']} Champion",
        description=f"# 👑 {champion_name}\n\nCongratulations — the season is complete!",
        color=discord.Color.gold(),
    )
    return embed


def build_consolation_champion_embed(season: dict, champion_name: str) -> discord.Embed:
    """Posted right after the champion embed when the consolation final resolves."""
    return discord.Embed(
        title=f"🎗️ {season['name']} Consolation Bracket Winner",
        description=f"# {champion_name}\n\nWon the consolation bracket to close out the season.",
        color=discord.Color.teal(),
    )


def build_bracket_update_embed(season: dict, round_label: str, title_lines: list[str],
                               consolation_lines: list[str], bracket_link: str) -> discord.Embed:
    """
    Posted when a playoff week wraps, in place of the standings table
    (playoff games don't change standings): who won in each bracket.
    """
    embed = discord.Embed(
        title=f"🏆 {round_label}: Results",
        description=f"[See the full bracket]({bracket_link})",
        color=discord.Color.gold(),
    )
    if title_lines:
        embed.add_field(name="🏆 Playoffs", value="\n".join(title_lines), inline=False)
    if consolation_lines:
        embed.add_field(name="🎗️ Consolation Bracket", value="\n".join(consolation_lines), inline=False)
    return embed


def build_standings_embed(season: dict, rows: list[dict]) -> discord.Embed:
    """
    Standings embed — same builder used by both the weekly auto-post
    (after a resolution batch) and the on-demand /voltball_standings command.
    """
    if not rows:
        return discord.Embed(title=f"🏆 {season['name']} Standings", description="No standings yet.", color=discord.Color.gold())

    lines = []
    for i, r in enumerate(rows, start=1):
        lines.append(f"{i}. **{r['team_name']}** — {r['wins']}-{r['losses']}")

    status_label = {"upcoming": "Not Started", "active": "In Progress", "playoffs": "Playoffs", "complete": "Final"}.get(season["status"], season["status"])
    embed = discord.Embed(
        title=f"🏆 {season['name']} Standings",
        description="\n".join(lines),
        color=discord.Color.gold(),
    )
    embed.set_footer(text=f"Week {season['current_week']} of {season['week_count']} · {status_label}")
    return embed
