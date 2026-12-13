"""AI second opinions on buy ideas, from Claude and (optionally) Grok.

Every buy idea that has already passed the playbook's risk check can be shown to one or more AI models,
with the numbers the bot sees: research checks, chart setup, exit plan, Time Machine odds and the latest
headlines. Each model answers BUY or SKIP with a confidence and a one-line reason.

  advisor mode : the answers are shown on your phone; the bot decides as before
  veto mode    : a confident SKIP from any model stops the buy (AI can stop a trade, never start one)

Keys go in the host's environment settings, never in chat:
  ANTHROPIC_API_KEY  - Claude (claude-opus-5-5 by default; AI_CLAUDE_MODEL to change)
  XAI_API_KEY        - Grok (AI_GROK_MODEL, default grok-4.7; check docs.x.ai for current model names)

Calls run in a background thread so the bot never waits on them, and are capped per day to control cost.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import os
import threading
import time
import urllib.request
from datetime import date

log = logging.getLogger("bot")

SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["BUY", "SKIP"]},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "confidence", "reason"],
    "additionalProperties": False,
}

SYSTEM = (
    "You review buy ideas for a cautious automated swing-trading bot that holds US stocks for up to two weeks. "
    "The bot has already checked its own rules. Your job is a second opinion: look for reasons NOT to buy that the "
    "numbers or headlines show (an earnings report or big event inside the holding period, a stock that has already "
    "run up and is likely chasing a top, poor odds, a fresh downgrade or legal trouble, a falling market). "
    "Prefer buying pullbacks in uptrends over chasing. If the idea looks sound, say BUY. "
    "Answer only with the JSON object: verdict BUY or SKIP, confidence 0-100, and one short plain-English reason."
)


def idea_text(sig, news: list[dict] | None) -> str:
    """The buy idea, written out for a model to read."""
    lines = [f"Stock: {sig.symbol} at about ${sig.price:,.2f}", f"Why the bot wants it: {sig.reason}"]
    if sig.plan:
        p = sig.plan
        lines.append(f"Plan: stop ${p['stop']:,.2f}, target ${p['target']:,.2f}, sell within {p['max_days']} trading days")
    if sig.odds and sig.odds.get("replays"):
        o = sig.odds
        lines.append(f"Time Machine ({o['replays']} replays of the stock's own past days): target first {o['target_first']}%, "
                     f"stop first {o['stop_first']}%, neither {o['neither']}%")
    lines.append("Checks:")
    lines += [f"  {n}" for n in (sig.notes or [])[:16]]
    if news:
        lines.append("Headlines, last 48 hours:")
        lines += [f"  {n.get('time') or ''} {n['headline']} [{', '.join(n.get('tags') or [])}]" for n in news[:6]]
    else:
        lines.append("Headlines: none available")
    return "\n".join(lines)


class ClaudeReviewer:
    name = "Claude"

    def __init__(self, model: str):
        import anthropic
        self.client = anthropic.Anthropic(max_retries=2, timeout=60.0)
        self.model = model

    def review(self, text: str) -> dict:
        r = self.client.beta.messages.create(
            model=self.model, max_tokens=2000, system=SYSTEM,
            messages=[{"role": "user", "content": text}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            # if a safety classifier declines, the API retries on a suitable model inside the same call
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
        if r.stop_reason == "refusal":
            raise RuntimeError("declined to answer")
        out = next(b.text for b in r.content if b.type == "text")
        return json.loads(out)


class GrokReviewer:
    name = "Grok"
    URL = "https://api.x.ai/v1/chat/completions"

    def __init__(self, key: str, model: str):
        self.key, self.model = key, model

    def review(self, text: str) -> dict:
        body = {"model": self.model, "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "review", "schema": SCHEMA, "strict": True}}}
        req = urllib.request.Request(self.URL, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
        return json.loads(data["choices"][0]["message"]["content"])


class AIPanel:
    """Asks every configured model about a buy idea, in the background, within a daily budget."""

    def __init__(self, cfg: dict, reviewers: list | None = None):
        self.mode = (os.getenv("AI_MODE") or cfg.get("mode", "veto")).strip().lower()
        self.min_conf = int(cfg.get("veto_confidence", 60))
        self.max_calls = int(os.getenv("AI_MAX_CALLS_PER_DAY") or cfg.get("max_calls_per_day", 60))
        self.reviewers = reviewers if reviewers is not None else self._from_env()
        self.pool = cf.ThreadPoolExecutor(max_workers=3, thread_name_prefix="ai") if self.reviewers else None
        self.done: list = []          # (signal, opinions) ready for the trading bot
        self.lock = threading.Lock()
        self.day, self.calls = date.today(), 0
        self.pending: set[str] = set()

    @staticmethod
    def _from_env() -> list:
        out = []
        if os.getenv("ANTHROPIC_API_KEY"):
            try:
                out.append(ClaudeReviewer(os.getenv("AI_CLAUDE_MODEL", "claude-opus-5-5")))
            except Exception as e:
                log.warning("Claude reviewer unavailable: %s", e)
        if os.getenv("XAI_API_KEY"):
            out.append(GrokReviewer(os.environ["XAI_API_KEY"], os.getenv("AI_GROK_MODEL", "grok-4.7")))
        return out

    @property
    def enabled(self) -> bool:
        return bool(self.reviewers) and self.mode in ("veto", "advisor")

    def names(self) -> list[str]:
        return [r.name for r in self.reviewers]

    def submit(self, sig, news=None) -> bool:
        """Start a review. False if there's no budget left today (the bot then decides without AI)."""
        if not self.enabled or sig.symbol in self.pending:
            return False
        if date.today() != self.day:
            self.day, self.calls = date.today(), 0
        if self.calls + len(self.reviewers) > self.max_calls:
            return False
        self.calls += len(self.reviewers)
        self.pending.add(sig.symbol)
        self.pool.submit(self._run, sig, news)
        return True

    def _run(self, sig, news) -> None:
        try:
            news = news() if callable(news) else news   # headlines are fetched here, off the trading thread
        except Exception:
            news = None
        text = idea_text(sig, news)
        ops = []
        for r in self.reviewers:
            t0 = time.time()
            try:
                a = r.review(text)
                ops.append({"ai": r.name, "verdict": str(a["verdict"]).upper(), "confidence": int(a["confidence"]),
                            "reason": str(a["reason"])[:240], "secs": round(time.time() - t0, 1)})
            except Exception as e:
                log.warning("%s review of %s failed: %s", r.name, sig.symbol, e)
                ops.append({"ai": r.name, "verdict": "ERROR", "confidence": 0, "reason": str(e)[:160]})
        with self.lock:
            self.done.append((sig, ops))
            self.pending.discard(sig.symbol)

    def ready(self) -> list:
        with self.lock:
            out, self.done = self.done, []
        return out

    def vetoed(self, ops: list[dict]) -> dict | None:
        """In veto mode: the first confident SKIP, if any."""
        if self.mode != "veto":
            return None
        return next((o for o in ops if o["verdict"] == "SKIP" and o["confidence"] >= self.min_conf), None)
