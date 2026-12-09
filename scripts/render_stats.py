#!/usr/bin/env python3
"""Render GitHub profile stat cards that include private repositories.

Runs in GitHub Actions with a personal access token (STATS_TOKEN secret).
Writes only aggregate numbers to SVG: no repository names, descriptions,
or commit messages ever leave the API response.

Env:
  GH_STATS_TOKEN  PAT that can read your private repos (classic: repo + read:user)
  GH_USER         GitHub login
  EXCLUDE_LANGS   comma-separated languages to leave out of the language card
  OUT_DIR         output folder (default: stats)
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from html import escape

API = "https://api.github.com/graphql"

REPOS_QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    createdAt
    contributionsCollection { contributionYears }
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER, isFork: false) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        isPrivate
        isArchived
        pushedAt
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name color } }
        }
      }
    }
  }
}
"""

YEAR_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      restrictedContributionsCount
      contributionCalendar { totalContributions }
    }
  }
}
"""


def gql(token, query, variables):
    req = urllib.request.Request(
        API,
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}", "User-Agent": "profile-stats"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        body = json.load(r)
    if "errors" in body:
        # Error text can mention repo names; print only the error types.
        kinds = sorted({e.get("type", "ERROR") for e in body["errors"]})
        sys.exit(f"GraphQL error(s): {', '.join(kinds)}")
    return body["data"]


def collect(token, login):
    repos, cursor, user = [], None, None
    while True:
        data = gql(token, REPOS_QUERY, {"login": login, "cursor": cursor})
        user = data["user"]
        page = user["repositories"]
        repos.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    now = datetime.now(timezone.utc)
    years = sorted(user["contributionsCollection"]["contributionYears"])
    lifetime = 0
    for y in years:
        start = datetime(y, 1, 1, tzinfo=timezone.utc)
        end = min(datetime(y, 12, 31, 23, 59, 59, tzinfo=timezone.utc), now)
        c = gql(token, YEAR_QUERY, {"login": login, "from": start.isoformat(), "to": end.isoformat()})
        lifetime += c["user"]["contributionsCollection"]["contributionCalendar"]["totalContributions"]

    last = gql(token, YEAR_QUERY, {
        "login": login,
        "from": (now - timedelta(days=365)).isoformat(),
        "to": now.isoformat(),
    })["user"]["contributionsCollection"]

    cutoff = now - timedelta(days=90)
    active = sum(
        1 for r in repos
        if r["pushedAt"] and datetime.fromisoformat(r["pushedAt"].replace("Z", "+00:00")) >= cutoff
    )
    return {
        "total_repos": len(repos),
        "private_repos": sum(1 for r in repos if r["isPrivate"]),
        "active_90d": active,
        "contrib_year": last["contributionCalendar"]["totalContributions"],
        "commits_year": last["totalCommitContributions"] + last["restrictedContributionsCount"],
        "contrib_lifetime": lifetime,
        "since": years[0] if years else now.year,
        "repos": repos,
    }


def languages(repos, exclude, top=8):
    totals, colors = {}, {}
    for r in repos:
        for e in r["languages"]["edges"]:
            name = e["node"]["name"]
            if name in exclude:
                continue
            totals[name] = totals.get(name, 0) + e["size"]
            colors[name] = e["node"]["color"] or "#8b949e"
    grand = sum(totals.values()) or 1
    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    shown = ranked[:top]
    other = sum(v for _, v in ranked[top:])
    out = [(n, v / grand, colors[n]) for n, v in shown]
    if other:
        out.append(("Other", other / grand, "#8b949e"))
    return out


STYLE = """
  <style>
    .bg { fill: #ffffff; stroke: #d0d7de; }
    .t  { font: 600 15px -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif; fill: #1f2328; }
    .l  { font: 400 12px -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif; fill: #59636e; }
    .v  { font: 600 22px -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif; fill: #1f2328; }
    .s  { font: 400 11px -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif; fill: #59636e; }
    .track { fill: #eaeef2; }
    @media (prefers-color-scheme: dark) {
      .bg { fill: #0d1117; stroke: #30363d; }
      .t, .v { fill: #e6edf3; }
      .l, .s { fill: #9198a1; }
      .track { fill: #21262d; }
    }
  </style>
"""


def fmt(n):
    return f"{n:,}"


def stats_svg(s):
    w, h = 495, 195
    tiles = [
        (fmt(s["contrib_year"]), "contributions, past year"),
        (fmt(s["commits_year"]), "commits, past year"),
        (fmt(s["contrib_lifetime"]), f"contributions since {s['since']}"),
        (fmt(s["total_repos"]), f"repositories ({s['private_repos']} private)"),
        (fmt(s["active_90d"]), "repos pushed in last 90 days"),
    ]
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="GitHub activity, including private repositories">',
             STYLE,
             f'<rect class="bg" x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="6"/>',
             '<text class="t" x="20" y="32">GitHub activity</text>',
             '<text class="s" x="20" y="50">Includes private repositories · updated daily</text>']
    # 3 tiles on row 1, 2 on row 2
    positions = [(20, 92), (180, 92), (340, 92), (20, 160), (180, 160)]
    for (val, label), (x, y) in zip(tiles, positions):
        parts.append(f'<text class="v" x="{x}" y="{y}">{escape(val)}</text>')
        parts.append(f'<text class="l" x="{x}" y="{y+18}">{escape(label)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def langs_svg(langs):
    w = 495
    rows = (len(langs) + 1) // 2
    h = 92 + rows * 24
    bar_x, bar_w, bar_y = 20, w - 40, 62
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="Languages across all repositories">',
             STYLE,
             f'<rect class="bg" x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="6"/>',
             '<text class="t" x="20" y="32">Languages</text>',
             '<text class="s" x="20" y="50">By code size, public and private repositories</text>',
             f'<clipPath id="r"><rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="10" rx="5"/></clipPath>',
             f'<rect class="track" x="{bar_x}" y="{bar_y}" width="{bar_w}" height="10" rx="5"/>',
             '<g clip-path="url(#r)">']
    x = bar_x
    for _, frac, color in langs:
        seg = bar_w * frac
        parts.append(f'<rect x="{x:.2f}" y="{bar_y}" width="{seg:.2f}" height="10" fill="{color}"/>')
        x += seg
    parts.append("</g>")
    for i, (name, frac, color) in enumerate(langs):
        col, row = i % 2, i // 2
        lx = 20 + col * 237
        ly = 98 + row * 24
        parts.append(f'<circle cx="{lx+5}" cy="{ly-4}" r="5" fill="{color}"/>')
        parts.append(f'<text class="l" x="{lx+16}" y="{ly}">{escape(name)} <tspan class="s">{frac*100:.1f}%</tspan></text>')
    parts.append("</svg>")
    return "\n".join(parts)


def main():
    token = os.environ.get("GH_STATS_TOKEN")
    login = os.environ.get("GH_USER")
    if not token or not login:
        sys.exit("Set GH_STATS_TOKEN and GH_USER")
    exclude = {x.strip() for x in os.environ.get("EXCLUDE_LANGS", "").split(",") if x.strip()}
    out = os.environ.get("OUT_DIR", "stats")
    os.makedirs(out, exist_ok=True)

    s = collect(token, login)
    with open(os.path.join(out, "activity.svg"), "w") as f:
        f.write(stats_svg(s))
    with open(os.path.join(out, "languages.svg"), "w") as f:
        f.write(langs_svg(languages(s["repos"], exclude)))
    print(f"Wrote {out}/activity.svg and {out}/languages.svg")


if __name__ == "__main__":
    main()
