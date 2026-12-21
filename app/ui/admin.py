"""Admin console: teams, keys, budgets, policies and spend, server rendered."""
import html
import uuid

from fastapi import APIRouter, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse

from ..config import settings
from ..db import pool
from .pages import footer, head, header

router = APIRouter()

CSS = ("body{font-family:system-ui,sans-serif;margin:24px;color:#1b1b1b}"
       "table{border-collapse:collapse;width:100%;margin:12px 0}"
       "th,td{border-bottom:1px solid #e5e5e5;padding:6px 8px;text-align:left;font-size:14px}"
       "th{background:#fafafa;font-weight:600}h1{font-size:22px}h2{font-size:17px;margin-top:28px}"
       "input,select{padding:5px;margin-right:6px;font-size:14px}"
       "button{padding:5px 10px;font-size:14px;cursor:pointer}.muted{color:#666;font-size:13px}")


def _empty(msg):
    return "<div class='empty'>" + html.escape(msg) + "</div>"


def _pill(text, kind=""):
    cls = "pill" + (" " + kind if kind else "")
    return "<span class='" + cls + "'>" + html.escape(str(text)) + "</span>"


def _table(headers, rows, empty_msg):
    if not rows:
        return _empty(empty_msg)
    head_html = "".join("<th>" + html.escape(h) + "</th>" for h in headers)
    return "<table><tr>" + head_html + "</tr>" + "".join(rows) + "</table>"


def _page(title, body):
    return ("<!doctype html><html><head><meta charset='utf-8'><title>" + html.escape(title) +
            "</title><style>" + CSS + "</style></head><body><p class='muted'>Tomato AI Platform admin</p>"
            "<h1>" + html.escape(title) + "</h1>" + body + "</body></html>")


@router.get("/admin", response_class=HTMLResponse)
async def admin_home(token: str = Query(default="")):
    read_only = token != settings.admin_token
    teams = await pool().fetch("""
        select t.id, t.name, t.rpm, t.budget_inr, t.policy,
               coalesce(sum(s.cost_inr), 0) as spend_24h,
               coalesce(sum(s.prompt_tokens + s.completion_tokens), 0) as tokens_24h
        from teams t left join spend_ledger s on s.team_id = t.id and s.created_at >= now() - interval '24 hours'
        where t.name not like 'eval-%'
        group by t.id order by spend_24h desc limit 40
    """)
    stats = await pool().fetchrow("""
        select count(*) as requests,
               coalesce(percentile_cont(0.5) within group (order by latency_ms), 0) as p50,
               coalesce(percentile_cont(0.95) within group (order by latency_ms), 0) as p95,
               count(*) filter (where cache_hit) as hits,
               count(*) filter (where status = 'blocked') as blocked,
               coalesce(sum(cost_inr), 0) as spend
        from traces where created_at >= now() - interval '24 hours'
    """)
    test_teams = await pool().fetchval("select count(*) from teams where name like 'eval-%'")
    recent = await pool().fetch("""
        select t.request_id, tm.name as team, t.provider, t.model, t.status, t.http_status,
               t.cache_hit, t.fallback_used, t.attempts, t.latency_ms, t.upstream_ms,
               coalesce(t.prompt_tokens, 0) + coalesce(t.completion_tokens, 0) as tokens,
               coalesce(t.cost_inr, 0) as cost,
               to_char(t.created_at + interval '5 hours 30 minutes', 'HH24:MI:SS') as at_ist
        from traces t join teams tm on tm.id = t.team_id
        order by t.created_at desc limit 12
    """)
    prompt_rows = await pool().fetch("""
        select p.name, p.description,
               max(v.version) filter (where v.status = 'live') as live_version,
               count(v.id) as versions,
               to_char(max(v.created_at) + interval '5 hours 30 minutes', 'DD Mon HH24:MI') as updated
        from prompts p left join prompt_versions v on v.prompt_id = p.id
        group by p.id, p.name, p.description
        order by max(v.created_at) desc nulls last limit 12
    """)
    shadow_stats = await pool().fetchrow("""
        select count(*) as comparisons,
               coalesce(avg(similarity), 0) as mean_similarity,
               count(*) filter (where status <> 'ok') as failures
        from shadow_results
    """)
    shadow_recent = await pool().fetch("""
        select request_id, primary_model, shadow_model, primary_ms, shadow_ms, similarity, status,
               to_char(created_at + interval '5 hours 30 minutes', 'DD Mon HH24:MI') as at_ist
        from shadow_results order by created_at desc limit 5
    """)
    runs = await pool().fetch("""
        select r.id, d.name as dataset, r.version_a, r.version_b, r.models, r.status,
               to_char(r.created_at + interval '5 hours 30 minutes', 'DD Mon HH24:MI') as started,
               (select m.value from eval_metrics m
                 where m.run_id = r.id and m.metric = 'accuracy'
                 order by m.computed_at desc limit 1) as accuracy,
               (select string_agg(distinct m.metric, ', ') from eval_metrics m
                 where m.run_id = r.id) as metric_names,
               (select count(*) from eval_metrics m where m.run_id = r.id) as metrics
        from eval_runs r join eval_datasets d on d.id = r.dataset_id
        order by r.created_at desc limit 6
    """)

    rows = ""
    for r in teams:
        if read_only:
            change = "<span class='muted'>read only</span>"
        else:
            change = ("<form method='post' action='/admin/team/" + str(r["id"]) + "/policy?token=" + token + "'>"
                      "<select name='policy'><option>cheapest</option><option>fastest</option>"
                      "<option>quality</option></select><button>set</button></form>")
        rows += ("<tr><td>" + html.escape(r["name"]) + "</td><td>" + str(r["rpm"]) + "</td><td>"
                 + str(float(r["budget_inr"])) + "</td><td>" + html.escape(r["policy"]) + "</td><td>"
                 + str(int(r["tokens_24h"])) + "</td><td>" + str(round(float(r["spend_24h"]), 4))
                 + "</td><td>" + change + "</td></tr>")

    note = ("Read only view. Anyone can look; changing anything needs the admin token."
            if read_only else "Signed in as admin.")
    reqs = int(stats["requests"])
    cards = ("<div class='grid three' style='margin-bottom:8px'>"
             "<div class='card'><h3>Requests, 24h</h3><p class='num'>" + str(reqs) + "</p></div>"
             "<div class='card'><h3>Latency p50 / p95</h3><p class='num'>"
             + str(round(float(stats["p50"]))) + " ms / " + str(round(float(stats["p95"]))) + " ms</p></div>"
             "<div class='card'><h3>Spend, 24h</h3><p class='num'>"
             + str(round(float(stats["spend"]), 4)) + " INR</p></div></div>"
             "<div class='grid three'><div class='card'><h3>Cache hits</h3><p class='num'>"
             + str(int(stats["hits"])) + (" (" + str(round(100.0 * int(stats["hits"]) / reqs)) + "%)" if reqs else "")
             + "</p></div><div class='card'><h3>Refused by guardrails</h3><p class='num'>"
             + str(int(stats["blocked"])) + "</p></div><div class='card'><h3>Test teams hidden</h3><p class='num'>"
             + str(int(test_teams)) + "</p><p>Created by the eval hooks and the smoke tests.</p></div></div>")

    labels = {"ok": "ok", "cache_hit": "cache hit", "blocked": "refused by guardrails",
              "error": "error", "rate_limited": "rate limited", "budget": "over budget"}
    trace_rows = []
    for r in recent:
        label = labels.get(r["status"], str(r["status"]).replace("_", " "))
        badge = _pill(label, "ok" if r["status"] == "ok" else "warn")
        extra = ""
        if r["cache_hit"] and r["status"] != "cache_hit":
            extra += " cache"
        extra += " fallback" if r["fallback_used"] else ""
        extra += (" retries:" + str(r["attempts"] - 1)) if r["attempts"] > 1 else ""
        trace_rows.append(
            "<tr><td class='mono'>" + html.escape(r["at_ist"] or "") + "</td>"
            "<td>" + html.escape(r["team"]) + "</td>"
            "<td class='mono'>" + html.escape((r["provider"] or "-") + " / " + (r["model"] or "-")) + "</td>"
            "<td>" + badge + html.escape(extra) + "</td>"
            "<td class='num'>" + str(r["latency_ms"] or 0) + " ms</td>"
            "<td class='num'>" + str(int(r["tokens"])) + "</td>"
            "<td class='num'>" + str(round(float(r["cost"]), 5)) + "</td></tr>")

    prompt_rows_html = []
    for r in prompt_rows:
        live = ("v" + str(r["live_version"])) if r["live_version"] else "none live"
        prompt_rows_html.append(
            "<tr><td class='mono'>" + html.escape(r["name"]) + "</td>"
            "<td>" + html.escape(r["description"] or "") + "</td>"
            "<td>" + _pill(live, "ok" if r["live_version"] else "") + "</td>"
            "<td class='num'>" + str(int(r["versions"])) + "</td>"
            "<td class='mono'>" + html.escape(r["updated"] or "-") + "</td></tr>")

    run_rows = []
    for r in runs:
        versions = ("v" + str(r["version_a"]) + " vs v" + str(r["version_b"])
                    if r["version_a"] and r["version_b"] else "one version")
        models = ", ".join(r["models"] or [])
        if r["accuracy"] is not None:
            numbers = "accuracy " + str(round(float(r["accuracy"]), 2))
        else:
            numbers = r["metric_names"] or "no numbers stored"
        links = ("<a href='/v1/evals/runs/" + str(r["id"]) + "/report'>report</a> &middot; "
                 "<a href='/v1/evals/runs/" + str(r["id"]) + "/audit'>audit</a>")
        run_rows.append(
            "<tr><td class='mono'>" + html.escape(r["dataset"]) + "</td>"
            "<td>" + html.escape(versions) + "</td>"
            "<td class='mono'>" + html.escape(models) + "</td>"
            "<td>" + _pill(r["status"], "ok" if r["status"] in ("done", "finished") else "") + "</td>"
            "<td class='num'>" + str(int(r["metrics"])) + "</td>"
            "<td class='mono'>" + html.escape(numbers) + "</td>"
            "<td>" + links + "</td></tr>")

    shadow_rows = []
    for r in shadow_recent:
        sim = "-" if r["similarity"] is None else str(round(float(r["similarity"]), 2))
        shadow_rows.append(
            "<tr><td class='mono'>" + html.escape(r["at_ist"] or "") + "</td>"
            "<td class='mono'>" + html.escape(r["request_id"]) + "</td>"
            "<td class='mono'>" + html.escape(r["primary_model"] or "-") + " / "
            + str(r["primary_ms"] or 0) + " ms</td>"
            "<td class='mono'>" + html.escape(r["shadow_model"] or "-") + " / "
            + str(r["shadow_ms"] or 0) + " ms</td>"
            "<td class='num'>" + sim + "</td>"
            "<td>" + _pill(r["status"], "ok" if r["status"] == "ok" else "warn") + "</td></tr>")
    comparisons = int(shadow_stats["comparisons"])
    shadow_head = ("<h2>Shadow traffic</h2>"
                   "<p class='muted'>A request with <code>X-Tomato-Shadow: &lt;model&gt;</code> also sends a "
                   "copy to that model. The caller gets the same answer at the same speed; the copy is "
                   "compared afterwards with a deterministic text similarity, so a decision to switch "
                   "models can be argued with numbers.</p>")
    if comparisons:
        shadow_head += ("<p class='muted'>" + str(comparisons) + " comparisons, mean similarity "
                        + str(round(float(shadow_stats["mean_similarity"]), 3)) + ", "
                        + str(int(shadow_stats["failures"])) + " failed copies.</p>")
    shadow_table = _table(["time", "request", "primary", "shadow", "similarity", "status"],
                          shadow_rows,
                          "Nothing shadowed yet. Send a request with X-Tomato-Shadow set to a known model.")
    ops = ("<h2>Recent requests</h2>"
           "<p class='muted'>Every request writes one trace. Times are IST. Cache and fallback "
           "are the two things the gateway does to a request before a provider sees it.</p>"
           + _table(["time", "team", "provider / model", "status", "latency", "tokens", "cost INR"],
                    trace_rows, "No requests yet. Send one with the demo key or the smoke script and it appears here.")
           + "<h2>Prompts</h2>"
           "<p class='muted'>One prompt, many versions. The eval runner compares two versions "
           "against the same dataset, and promoting one makes it live for the next request.</p>"
           + _table(["prompt", "what it is for", "live version", "versions", "last change"],
                    prompt_rows_html, "No prompts yet. POST /v1/prompts creates the first one.")
           + "<h2>Eval runs</h2>"
           "<p class='muted'>Each run stores one row per metric, and every row carries the run id "
           "and the code path that computed it. The report refuses to print if any number cannot be "
           "traced back, which is what the audit link checks.</p>"
           + _table(["dataset", "versions", "models", "status", "metric rows", "what was measured", "numbers"],
                    run_rows, "No eval runs yet. POST /v1/evals/runs starts one.")
           + shadow_head + shadow_table)

    teams_table = ("<table><tr><th>team</th><th>rpm</th><th>budget INR</th><th>policy</th>"
                   "<th>tokens 24h</th><th>spend INR 24h</th><th>change</th></tr>" + rows + "</table>"
                   if rows else _empty("No teams yet. Create one below and its key is shown once."))
    body = ("<p class='muted'>" + note + "</p>" + cards + "<h2>Teams (24h)</h2>" + teams_table + ops)

    if read_only:
        return HTMLResponse(head("Console - Tomato") + header() + "<main class='wrap section console'>" + body + "</main>" + footer())
    body += ("<h2>New team</h2><form method='post' action='/admin/teams?token=" + token + "'>"
             "<input name='name' placeholder='team name' required>"
             "<input name='rpm' placeholder='rpm' value='120' size='5'>"
             "<input name='budget_inr' placeholder='budget INR' value='500' size='6'>"
             "<select name='policy'><option>cheapest</option><option>fastest</option>"
             "<option>quality</option></select><button>create team</button></form>")
    return HTMLResponse(head("Console - Tomato") + header() + "<main class='wrap section console'>" + body + "</main>" + footer())


@router.post("/admin/teams")
async def admin_create_team(token: str = Query(default=""), name: str = Form(...), rpm: int = Form(120),
                            budget_inr: float = Form(500), policy: str = Form("cheapest")):
    if token != settings.admin_token:
        return HTMLResponse("unauthorised", status_code=401)
    from ..control.api import TeamIn, create_team
    row, plain = await create_team(TeamIn(name=name, rpm=rpm, budget_inr=budget_inr, policy=policy))
    body = ("<p>Team <b>" + html.escape(name) + "</b> created.</p><p>API key, shown once: <code>" +
            html.escape(plain) + "</code></p><p><a href='/admin?token=" + token + "'>back</a></p>")
    return HTMLResponse(_page("Team created", body))


@router.post("/admin/team/{team_id}/policy")
async def admin_set_policy(team_id: str, token: str = Query(default=""), policy: str = Form(...)):
    if token != settings.admin_token:
        return HTMLResponse("unauthorised", status_code=401)
    await pool().execute("update teams set policy = $2 where id = $1", uuid.UUID(team_id), policy)
    return RedirectResponse("/admin?token=" + token, status_code=303)
