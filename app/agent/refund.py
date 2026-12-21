"""Reference application: a refund-resolution agent.

It has tools over a mock orders table and reaches models only through the gateway,
with its own team key. Every step it takes is a gateway call, so every step shows up
in the traces like any other team's traffic.
"""
import asyncio
import json
import os

import httpx
from fastapi import APIRouter
from pydantic import BaseModel

from ..db import pool
from ..evals.runner import ensure_internal_key

router = APIRouter()

SYSTEM = (
    "You are Tomato's refund-resolution agent. Use the tools to look up the order and the "
    "refund policy before you answer. Refund only what the policy allows. Be brief, say what "
    "you did and why, and never invent an order id."
)

TOOLS = [
    {"type": "function", "function": {
        "name": "get_order", "description": "Look up an order by id",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}}},
    {"type": "function", "function": {
        "name": "get_policy", "description": "Read the refund policy",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "issue_refund", "description": "Issue a refund for an order, in rupees",
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string"}, "amount_inr": {"type": "number"}, "reason": {"type": "string"}},
            "required": ["order_id", "amount_inr", "reason"]}}},
]

POLICY = (
    "Refunds are allowed within 7 days of delivery. Opened perishables are not refundable. "
    "Damaged items are refundable in full. Late deliveries over 3 days get a 50 percent "
    "refund unless the customer asks for a return instead. Refunds above INR 2000 need a "
    "manual review, so explain that instead of issuing it."
)


class RefundIn(BaseModel):
    message: str
    max_steps: int = 4


def _base_url():
    return os.getenv("INTERNAL_BASE_URL", "http://127.0.0.1:" + os.getenv("PORT", "8000"))


async def _seed_orders():
    await pool().execute("""
        create table if not exists orders (
          order_id text primary key,
          customer text not null,
          item text not null,
          amount_inr numeric(10,2) not null,
          status text not null,
          delivered_days_ago int,
          opened bool not null default false,
          damaged bool not null default false,
          late_days int not null default 0
        )
    """)
    rows = [
        ("4471", "Ramesh K", "Tomato sauce x4", 840.00, "delivered", 2, False, True, 0),
        ("5120", "Anita S", "Fresh tomatoes 2kg", 260.00, "delivered", 9, True, False, 0),
        ("6033", "Vikram P", "Tomato paste x2", 460.00, "delivered", 4, False, False, 5),
        ("7788", "Meera R", "Gift hamper", 3200.00, "delivered", 1, False, True, 0),
    ]
    async with pool().acquire() as conn:
        await conn.executemany(
            "insert into orders (order_id, customer, item, amount_inr, status, delivered_days_ago, opened, damaged, late_days) "
            "values ($1,$2,$3,$4,$5,$6,$7,$8,$9) on conflict (order_id) do nothing", rows)


async def _run_tool(name, args):
    if name == "get_order":
        row = await pool().fetchrow("select * from orders where order_id = $1", str(args.get("order_id", "")))
        if row is None:
            return {"error": "order not found"}
        return {k: (float(v) if k == "amount_inr" else v) for k, v in dict(row).items()}
    if name == "get_policy":
        return {"policy": POLICY}
    if name == "issue_refund":
        amount = float(args.get("amount_inr", 0))
        if amount > 2000:
            return {"error": "manual_review_required", "message": "Refunds above INR 2000 need manual review."}
        await pool().execute("update orders set status = 'refunded' where order_id = $1", str(args.get("order_id")))
        return {"refunded": True, "order_id": args.get("order_id"), "amount_inr": amount}
    return {"error": "unknown tool"}


@router.post("/agent/refund")
async def refund(data: RefundIn):
    await _seed_orders()
    key = await ensure_internal_key()
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": data.message}]
    steps = []
    async with httpx.AsyncClient(timeout=120) as client:
        for _ in range(max(1, min(data.max_steps, 6))):
            r = await client.post(
                _base_url() + "/v1/chat/completions",
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                json={"model": "auto", "messages": messages, "tools": TOOLS, "temperature": 0},
            )
            payload = r.json()
            message = (payload.get("choices") or [{}])[0].get("message") or {}
            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                return {"answer": message.get("content") or "", "steps": steps,
                        "request_id": (payload.get("x_tomato") or {}).get("request_id")}
            messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": tool_calls})
            for call in tool_calls:
                fn = call.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                result = await _run_tool(fn.get("name"), args)
                steps.append({"tool": fn.get("name"), "args": args, "result": result})
                messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": json.dumps(result)})
    return {"answer": "Stopped after the step limit without a final answer.", "steps": steps}
