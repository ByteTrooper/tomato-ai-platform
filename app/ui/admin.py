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
    body = ("<p class='muted'>" + note + "</p>" + cards +
            "<h2>Teams (24h)</h2>"
            "<table><tr><th>team</th><th>rpm</th><th>budget INR</th><th>policy</th><th>tokens 24h</th>"
            "<th>spend INR 24h</th><th>change</th></tr>" + rows + "</table>")

    if read_only:
        return HTMLResponse(head("Console - Tomato") + header() + "<main class='wrap section'>" + body + "</main>" + footer())
    body += ("<h2>New team</h2><form method='post' action='/admin/teams?token=" + token + "'>"
             "<input name='name' placeholder='team name' required>"
             "<input name='rpm' placeholder='rpm' value='120' size='5'>"
             "<input name='budget_inr' placeholder='budget INR' value='500' size='6'>"
             "<select name='policy'><option>cheapest</option><option>fastest</option>"
             "<option>quality</option></select><button>create team</button></form>")
    return HTMLResponse(head("Console - Tomato") + header() + "<main class='wrap section'>" + body + "</main>" + footer())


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
