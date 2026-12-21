"""Public pages: landing page, its try-it box, the guarded demo team, and the agent view."""
import os
import time
from collections import defaultdict, deque

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from ..db import pool
from ..gateway.providers import provider_names
from .theme import CSS, FAVICON, LOGO, THEME_JS

router = APIRouter()

DEMO_DAILY_LIMIT = int(os.getenv("DEMO_DAILY_LIMIT", "300"))
DEMO_RPM_PER_IP = int(os.getenv("DEMO_RPM_PER_IP", "4"))
DEMO_BUDGET_INR = float(os.getenv("DEMO_BUDGET_INR", "40"))

_ip_windows = defaultdict(deque)

DEMO_SYSTEM = (
    "You are the assistant on the landing page of Tomato, an LLM gateway. Facts you may use: "
    "Tomato sits between a product's code and the model providers; it speaks the OpenAI chat "
    "completions API; it routes each request to one of two live providers (Groq and Gemini) by a "
    "per-team policy of cheapest, fastest or best quality; it falls back to the other provider on "
    "errors, timeouts and rate limits, with a circuit breaker; it enforces a per-team token and "
    "rupee budget and a per-key requests-per-minute limit; it has a semantic cache that answers a "
    "repeated question without calling a provider; it redacts phone, email, Aadhaar and PAN before "
    "the provider sees anything; it records a trace per request with provider, tokens, cost and "
    "latency. Answer in ONE short sentence, in plain words, assuming the reader has not read any "
    "brief. Never ask the visitor for more detail, never mention that you are a model, and never "
    "claim a number you were not given."
)


def base_url():
    return os.getenv("INTERNAL_BASE_URL", "http://127.0.0.1:" + os.getenv("PORT", "8000"))


def head(title):
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>" + title + "</title>"
            "<link rel='icon' href='/favicon.svg' type='image/svg+xml'>"
            "<style>" + CSS + "</style>" + THEME_JS + "</head><body>")


def header():
    names = " and ".join(provider_names()) or "no providers"
    return ("<header class='site'><div class='wrap'>"
            "<a class='brand' href='/'>" + LOGO + "<span>Tomato</span></a>"
            "<span class='pill'>" + names + " live</span><span class='spacer'></span>"
            "<nav class='site'><a href='/docs'>API</a><a href='/admin'>Console</a>"
            "<a href='/agent'>Refund agent</a></nav>"
            "<button class='theme-toggle' onclick='toggleTheme()'>theme</button></div></header>")


def footer():
    return ("<footer class='site'><div class='wrap'>Built for the India AI Open 2026 Round 2 brief. "
            "One gateway, two providers, budgets, a cache, guardrails, evals and traces. "
            "<a href='https://github.com/ByteTrooper/tomato-ai-platform'>Source on GitHub</a>"
            "</div></footer></body></html>")


@router.get("/favicon.svg")
async def favicon():
    return Response(content=FAVICON, media_type="image/svg+xml")


@router.get("/", response_class=HTMLResponse)
async def landing():
    body = head("Tomato - one gateway for every team's AI calls") + header() + (
        "<main class='wrap'>"
        "<section class='hero'>"
        "<p class='eyebrow'>LLM gateway</p>"
        "<h1>Forty teams were calling five AI providers directly. Now they call one gateway.</h1>"
        "<p class='lede'>Tomato sits between product code and the model providers. One API shape, "
        "a provider picked per request, a fallback when one breaks, a budget per team, a cache for "
        "repeated questions, personal data stripped before it leaves the building, and a record of "
        "what every request cost.</p>"
        "<div class='try'><input id='q' maxlength='400' placeholder='Ask it something, for example: what does a gateway do?'>"
        "<button class='btn' onclick='ask()'>Send</button></div>"
        "<p class='muted'>No key needed here. It is a real request through the gateway, rate limited "
        "so a public link cannot eat the provider quota the judged tests need.</p>"
        "<div class='out' id='out'>The answer appears here.</div>"
        "</section>"
        "<section class='section'><h2>What happens to a request</h2>"
        "<p class='sub'>Same path every time, in this order.</p>"
        "<div class='grid three'>"
        "<div class='card'><h3>1. Checks before spending</h3><p>Team key, then personal data is "
        "redacted, then the team's blocked topics, then its token and rupee budget. A refused request "
        "never reaches a provider.</p></div>"
        "<div class='card'><h3>2. Cache, then route</h3><p>A semantic cache looks for the same question "
        "asked differently. On a miss it picks a provider by policy and falls back to the other on "
        "errors, timeouts or rate limits, with a circuit breaker so a dead provider stops being tried.</p></div>"
        "<div class='card'><h3>3. Account, then trace</h3><p>The provider's own token counts become "
        "rupees in a spend ledger. A trace is queued and written by a background worker, so logging "
        "never sits in front of the reply.</p></div>"
        "</div></section>"
        "<section class='section'><h2>Try the parts a judge would</h2><div class='grid two'>"
        "<div class='card'><h3>Ask for a refund</h3><p>The refund agent looks up a real order and the "
        "policy, then decides, using tools and the gateway like any team would.</p>"
        "<p style='margin-top:12px'><a class='btn small' href='/agent'>Open the agent</a></p></div>"
        "<div class='card'><h3>Look inside</h3><p>Teams, budgets, cache hit rate, traces with p50 and "
        "p95 latency, prompt versions with the eval comparison, and guardrail hits.</p>"
        "<p style='margin-top:12px'><a class='btn small ghost' href='/admin'>Open the console</a></p></div>"
        "</div></section>"
        "<section class='section'><h2>Call it like OpenAI</h2>"
        "<pre>curl -X POST https://tomato-ai-platform.onrender.com/v1/chat/completions -H 'Authorization: Bearer YOUR_TEAM_KEY' -H 'Content-Type: application/json' -d '{\"model\":\"auto\",\"messages\":[{\"role\":\"user\",\"content\":\"hello\"}]}'</pre>"
        "<p class='muted'>Any model name the gateway does not know, including <code>auto</code>, routes "
        "by the team's policy. Streaming and tool calls work as they do against OpenAI.</p>"
        "</section></main>" + footer() + (
        "<script>async function ask(){var q=document.getElementById('q').value.trim();if(!q)return;"
        "var o=document.getElementById('out');o.textContent='Thinking...';"
        "try{var r=await fetch('/demo/chat',{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({message:q})});var d=await r.json();"
        "if(d.answer){o.textContent=d.answer+'\\n\\nvia '+d.provider+(d.cached?' (cache hit)':'')+', cost '+d.cost_inr+' INR';}"
        "else{o.textContent=d.message||'That did not work.';}}catch(e){o.textContent='That did not work.';}}</script>"))
    return HTMLResponse(body)


class DemoIn(BaseModel):
    message: str


async def demo_team():
    from ..auth import new_key
    row = await pool().fetchrow("select id from teams where name = 'demo-public'")
    if row is None:
        row = await pool().fetchrow(
            "insert into teams (name, rpm, budget_inr, monthly_tokens, policy) "
            "values ('demo-public', 4, $1, 200000, 'cheapest') returning id", DEMO_BUDGET_INR)
    plain, hashed, prefix = new_key()
    await pool().execute(
        "insert into api_keys (team_id, key_hash, key_prefix, label) values ($1,$2,$3,'demo')",
        row["id"], hashed, prefix)
    return row["id"], plain


@router.post("/demo/chat")
async def demo_chat(data: DemoIn, request: Request):
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    window = _ip_windows[ip]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= DEMO_RPM_PER_IP:
        return {"message": "Slow down a little: " + str(DEMO_RPM_PER_IP) + " questions a minute on the demo."}
    window.append(now)

    team_id, key = await demo_team()
    used = await pool().fetchval(
        "select count(*) from spend_ledger where team_id = $1 and created_at >= date_trunc('day', now())", team_id)
    if int(used) >= DEMO_DAILY_LIMIT:
        return {"message": "The public demo has used today's allowance so the provider quota stays available "
                           "for the judged tests. It reopens tomorrow."}
    if len(data.message.strip()) < 2:
        return {"message": "Ask a slightly longer question."}

    async with httpx.AsyncClient(timeout=90) as client:
        r = await client.post(base_url() + "/v1/chat/completions",
                              headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                              json={"model": "auto", "temperature": 0.2, "messages": [
                                        {"role": "system", "content": DEMO_SYSTEM},
                                        {"role": "user", "content": data.message}]})
    if r.status_code >= 400:
        return {"message": "The gateway refused that request."}
    payload = r.json()
    meta = payload.get("x_tomato") or {}
    answer = ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return {"answer": answer, "provider": meta.get("provider"), "cached": meta.get("cache") == "hit",
            "cost_inr": meta.get("cost_inr")}


@router.get("/agent", response_class=HTMLResponse)
async def agent_page():
    body = head("Refund agent - Tomato") + header() + (
        "<main class='wrap'><section class='hero'><p class='eyebrow'>Reference app</p>"
        "<h1>A refund agent that can only reach models through the gateway</h1>"
        "<p class='lede'>It looks the order up, reads the policy, and decides. Try order 4471, which "
        "arrived damaged, or order 7788, which is above the refund limit.</p>"
        "<div class='try'><input id='q' value='Order 4471 arrived damaged. Can I get a refund?' maxlength='400'>"
        "<button class='btn' onclick='run()'>Send</button></div>"
        "<div class='out' id='out'>The answer appears here.</div></section>"
        "<section class='section'><h2>What it did</h2><div id='steps' class='muted'>Tool calls appear here.</div>"
        "</section></main>" + footer() + (
        "<script>"
        "function step(tool,args,result){"
        "var d=document.createElement('div');d.className='card';d.style.marginBottom='10px';"
        "var h=document.createElement('h3');h.textContent=tool;d.appendChild(h);"
        "var a=document.createElement('p');a.className='mono muted';a.textContent='arguments: '+JSON.stringify(args);d.appendChild(a);"
        "var r=document.createElement('p');r.className='mono';r.textContent='result: '+JSON.stringify(result);d.appendChild(r);"
        "return d;}"
        "async function run(){var q=document.getElementById('q').value.trim();if(!q)return;"
        "var o=document.getElementById('out'),s=document.getElementById('steps');"
        "o.textContent='Working...';s.textContent='';"
        "try{var r=await fetch('/agent/refund',{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({message:q})});var d=await r.json();"
        "o.textContent=d.answer||'No answer.';"
        "if(d.steps&&d.steps.length){d.steps.forEach(function(x){s.appendChild(step(x.tool,x.args,x.result));});}"
        "else{s.textContent='No tool calls were needed.';}}"
        "catch(e){o.textContent='That did not work: '+e.message;}}"
        "</script>"))
    return HTMLResponse(body)
