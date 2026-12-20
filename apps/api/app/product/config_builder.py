"""Recruiter input -> published interview definition -> per-session snapshot -> runner/evaluation config.

Three shapes, on purpose:
  * InterviewDef   what the recruiter published (stored in interview_configs.config, immutable once published);
  * snapshot       one session's concrete copy (sessions.config_snapshot): the exact questions THIS candidate was asked,
                   the intro that names them, and the rubric version. A later edit can never change a finished interview;
  * InterviewConfig (engine) / EvalConfig (evaluation) are views of the snapshot.

Anti-gaming: every competency carries 1-4 question variants and the variant a candidate gets is chosen from a hash of
their session id, so candidates comparing notes do not get identical question sets. The expected points and the rubric
are the same for every variant, so scores stay comparable.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.engine.planner import CLOSE_S, FLOOR_S, INTRO_S, allocate
from app.engine.ports import InterviewConfig, Question

MIN_COMPETENCIES, MAX_COMPETENCIES = 2, 6
MIN_MIN, MAX_MIN = 10, 60
DISCLOSURE_VERSION = "2026-12-v1"

# Things a recruiter (or a model drafting for them) must not ask a candidate about. Deliberately blunt: a false positive
# costs the recruiter one reworded question, a false negative puts a discriminatory question in a candidate's ear.
_PROTECTED = re.compile(
    r"\b(age|how old|date of birth|birthday|married|marital|husband|wife|spouse|pregnan\w*|children|kids|"
    r"religio\w*|church|faith|ethnic\w*|race|racial|nationality|citizen\w*|immigra\w*|visa status|disabilit\w*|"
    r"health condition\w*|medical|sexual orientation|gender identity|political party|union member\w*|"
    r"where are you (really )?from|accent)\b", re.I)

DISCLOSURE_TEXT = (
    "This interview is conducted by an AI interviewer, not a person. Your voice will be recorded and transcribed, "
    "and the recording and transcript will be kept by the hiring team and used to evaluate your answers. "
    "An AI system will draft a scored summary quoting your own words; a person on the hiring team reviews it and makes "
    "the decision. Nothing is decided by the AI alone. You can leave at any time, and you can ask the hiring team to "
    "delete your data."
)


def slugify(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return s[:40] or "skill"


def _clean_line(s: str, n: int) -> str:
    return re.sub(r"\s+", " ", s).strip()[:n]


class Competency(BaseModel):
    key: str = ""
    label: str = Field(min_length=2, max_length=80)
    weight: float = Field(default=1.0, gt=0, le=100)
    questions: list[str] = Field(min_length=1, max_length=4)
    expected_points: list[str] = Field(min_length=2, max_length=6)
    rubric_levels: str = Field(default="", max_length=1500)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return _clean_line(v, 80)

    @field_validator("questions")
    @classmethod
    def _questions(cls, v: list[str]) -> list[str]:
        out = [_clean_line(q, 400) for q in v if q.strip()]
        if not out:
            raise ValueError("at least one question is required")
        for q in out:
            if len(q.split()) < 4:
                raise ValueError("a question needs at least four words")
            if _PROTECTED.search(q):
                raise ValueError("question touches a protected characteristic; ask about the work, not the person")
        return out

    @field_validator("expected_points")
    @classmethod
    def _points(cls, v: list[str]) -> list[str]:
        out, seen = [], set()
        for p in v:
            p = _clean_line(p, 60).lower()
            if p and p not in seen:
                seen.add(p)
                out.append(p)
        if len(out) < 2:
            raise ValueError("at least two distinct expected points are required")
        return out


class InterviewDef(BaseModel):
    title: str = Field(min_length=2, max_length=80)
    jd: str = Field(default="", max_length=8000)
    duration_min: int = Field(default=25, ge=MIN_MIN, le=MAX_MIN)
    competencies: list[Competency] = Field(min_length=MIN_COMPETENCIES, max_length=MAX_COMPETENCIES)

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        v = re.sub(r"[^\w\s.,&/+#()'-]", "", v, flags=re.UNICODE)     # this string is SPOKEN by the agent: keep it plain
        return _clean_line(v, 80)

    @model_validator(mode="after")
    def _normalise(self) -> "InterviewDef":
        total = sum(c.weight for c in self.competencies)
        seen: set[str] = set()
        for c in self.competencies:
            c.key = c.key or slugify(c.label)
            base, i = c.key, 2
            while c.key in seen:                       # two criteria slugging to the same key stay distinct
                c.key, i = f"{base}_{i}", i + 1
            seen.add(c.key)
            c.weight = round(c.weight / total, 4)
        drift = round(1.0 - sum(c.weight for c in self.competencies), 4)
        self.competencies[0].weight = round(self.competencies[0].weight + drift, 4)   # weights must sum to exactly 1
        return self


def plan_preview(d: InterviewDef) -> dict[str, Any]:
    """What the recruiter sees before publishing: minutes per competency and any warning the engine would otherwise hit late."""
    dur = d.duration_min * 60.0
    warnings: list[str] = []
    avail = dur - INTRO_S - CLOSE_S - 0.08 * dur
    if avail <= 0:
        raise ValueError("duration too short")
    n = len(d.competencies)
    if n * FLOOR_S > avail:
        warnings.append(f"{n} competencies need at least {n * FLOOR_S / 60:.0f} min of question time but only "
                        f"{avail / 60:.0f} min is available: shorter answers will be allowed per competency. "
                        "Add time or drop a criterion.")
    plan = allocate(dur, {c.key: c.weight for c in d.competencies})
    return {"available_min": round(plan.available_s / 60, 1),
            "allocations": [{"key": c.key, "label": c.label, "minutes": round(plan.allocations[c.key] / 60, 1),
                             "weight": c.weight} for c in d.competencies],
            "warnings": warnings}


def rubric_version(d: InterviewDef) -> str:
    blob = json.dumps(d.model_dump(), sort_keys=True, separators=(",", ":")).encode()
    return "rv-" + hashlib.sha256(blob).hexdigest()[:12]


def _variant(session_id: str, key: str, n: int) -> int:
    return int(hashlib.sha256(f"{session_id}:{key}".encode()).hexdigest(), 16) % n


def first_name(full: str) -> str:
    tok = re.sub(r"[^A-Za-z\u00C0-\u024F\u0900-\u097F\u0B80-\u0BFF'-]", "", (full or "").strip().split(" ")[0])
    return tok[:30]


def intro_text(name: str, title: str, minutes: int, n_questions: int) -> str:
    hi = f"Hi {name}," if name else "Hi,"
    return (f"{hi} I'm an AI interviewer, not a person, and I'll be running your screening interview for the {title} role. "
            f"This conversation is being recorded and transcribed, and a person on the hiring team will review it and make the decision. "
            f"It takes about {minutes} minutes and I'll ask {n_questions} main questions, plus follow-ups. "
            "Take your time to think, you can interrupt me, and you can ask me to repeat or rephrase any question. Let's begin.")


def build_snapshot(d: InterviewDef, *, session_id: str, candidate_name: str, rubric: str) -> dict[str, Any]:
    qs, levels = [], {}
    for c in d.competencies:
        qs.append({"id": f"q_{c.key}", "competency": c.key, "text": c.questions[_variant(session_id, c.key, len(c.questions))],
                   "expected_points": list(c.expected_points), "tier": 2})
        if c.rubric_levels:
            levels[c.key] = c.rubric_levels
    name = first_name(candidate_name)
    return {
        "rubric_version": rubric, "modality": "voice", "role_title": d.title,
        "duration_s": float(d.duration_min * 60),
        "weights": {c.key: c.weight for c in d.competencies},
        "labels": {c.key: c.label for c in d.competencies},
        "questions": qs, "rubric_levels": levels, "anchors": {},
        "intro_text": intro_text(name, d.title, d.duration_min, len(qs)),
        "closing_text": (f"Thank you{', ' + name if name else ''}. That's the end of the interview. "
                         "A person on the hiring team will review it and be in touch. You can close this window now."),
    }


def snapshot_to_config(snap: dict[str, Any]) -> InterviewConfig:
    return InterviewConfig(
        duration_s=float(snap["duration_s"]), weights=dict(snap["weights"]),
        questions=tuple(Question(id=q["id"], competency=q["competency"], text=q["text"],
                                 expected_points=tuple(q["expected_points"]), tier=int(q.get("tier", 2)))
                        for q in snap["questions"]),
        intro_text=snap.get("intro_text", ""), closing_text=snap.get("closing_text", InterviewConfig.closing_text))
