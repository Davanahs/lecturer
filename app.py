import os
import json
import uuid
import re
from datetime import date, datetime
from typing import Any

import psycopg
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from groq import Groq
except ImportError:
    Groq = None

load_dotenv()

app = FastAPI(title="Lecturer Request Assistant")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class DraftInput(BaseModel):
    request_type: str
    payload: dict[str, Any] = Field(default_factory=dict)


class ChatInput(BaseModel):
    message: str


class DraftStore:
    def __init__(self):
        self.items: dict[str, dict] = {}

    def create(self, request_type: str, payload: dict):
        draft_id = str(uuid.uuid4())
        self.items[draft_id] = {
            "id": draft_id, "request_type": request_type, "payload": payload,
            "state": "draft", "missing_fields": [], "updated_at": datetime.now().isoformat()
        }
        return self.items[draft_id]

    def get(self, draft_id: str):
        return self.items.get(draft_id)

    def update(self, draft_id: str, payload: dict):
        item = self.items[draft_id]
        item["payload"] = payload
        item["updated_at"] = datetime.now().isoformat()
        return item

    def set_state(self, draft_id: str, state: str, missing_fields: list[str]):
        item = self.items[draft_id]
        item["state"] = state
        item["missing_fields"] = missing_fields
        item["updated_at"] = datetime.now().isoformat()
        return item


class NeonDraftStore:
    def __init__(self, url: str):
        self.url = url

    def connect(self):
        return psycopg.connect(self.url, connect_timeout=10)

    def ensure_schema(self):
        with open("schema.sql", "r", encoding="utf-8") as schema_file:
            schema = schema_file.read()
        with self.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(schema)

    def create(self, request_type: str, payload: dict):
        draft_id = str(uuid.uuid4())
        with self.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO request_drafts (id, lecturer_id, request_type, payload, state, missing_fields) "
                    "VALUES (%s, %s, %s, %s::jsonb, %s, %s::jsonb)",
                    (draft_id, os.getenv("MOCK_LECTURER_ID"), request_type, json.dumps(payload),
                     "draft", "[]"),
                )
        return self.get(draft_id)

    def get(self, draft_id: str):
        with self.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id, lecturer_id, request_type, payload, state, missing_fields, updated_at "
                    "FROM request_drafts WHERE id = %s",
                    (draft_id,),
                )
                row = cursor.fetchone()
        if not row:
            return None
        return {
            "id": str(row[0]),
            "lecturer_id": row[1],
            "request_type": row[2],
            "payload": row[3],
            "state": row[4],
            "missing_fields": row[5],
            "updated_at": row[6].isoformat(),
        }

    def update(self, draft_id: str, payload: dict):
        with self.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE request_drafts SET payload = %s::jsonb, updated_at = NOW() WHERE id = %s",
                    (json.dumps(payload), draft_id),
                )
        return self.get(draft_id)

    def set_state(self, draft_id: str, state: str, missing_fields: list[str]):
        with self.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE request_drafts SET state = %s, missing_fields = %s::jsonb, updated_at = NOW() WHERE id = %s",
                    (state, json.dumps(missing_fields), draft_id),
                )
        return self.get(draft_id)


database_url = os.getenv("DATABASE_URL")
if database_url:
    try:
        store = NeonDraftStore(database_url)
        store.ensure_schema()
    except Exception as exc:
        store = DraftStore()
        startup_database_error = f"{type(exc).__name__}: {exc}"
    else:
        startup_database_error = None
else:
    store = DraftStore()
    startup_database_error = "DATABASE_URL is not configured"
submitted_keys: set[str] = set()
memory_chats: dict[str, dict[str, Any]] = {}
memory_requests: dict[str, dict[str, Any]] = {}
memory_notifications: list[dict[str, Any]] = []

VALID_TYPES = {"leave_substitution", "av_support", "extra_tutorial"}
LEAVE_TYPES = {"casual", "sick", "medical", "earned", "duty"}

SUBSTITUTES = {
    "EMP1102": {"name": "Dr. A", "conflicts": [("2026-12-24", "10:00", "11:00")]},
    "EMP1117": {"name": "Dr. B", "conflicts": []},
}
AV_RESOURCES = {"projector": True, "microphone": False, "camera": True}


def normalize_payload(request_type: str, payload: dict) -> dict:
    payload = dict(payload)
    payload["request_type"] = request_type
    if request_type == "leave_substitution":
        payload.setdefault("affected_classes", [])
        normalized_classes = []
        for cls in payload.get("affected_classes", []):
            cls = dict(cls)
            raw_time = str(cls.get("time", "")).strip()
            normalized = normalize_class_time(raw_time)
            if normalized:
                cls["time"] = normalized
            normalized_classes.append(cls)
        payload["affected_classes"] = normalized_classes
        payload.setdefault("substitution", None)
        payload.setdefault("leave_duration", "single")
        if payload.get("leave_duration") == "single":
            payload["leave_to"] = payload.get("leave_to") or payload.get("date")
    elif request_type == "av_support":
        payload.setdefault("equipment", [])
        payload.setdefault("technician_required", False)
    elif request_type == "extra_tutorial":
        payload.setdefault("affected_students", None)
        payload.setdefault("av_requirements", [])
    return payload


def normalize_class_time(raw_time: str) -> str | None:
    match = re.fullmatch(
        r"\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:-|to)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*",
        raw_time,
        re.I,
    )
    if not match:
        return None
    start_hour, start_minute, start_meridiem, end_hour, end_minute, end_meridiem = match.groups()
    start_minute = start_minute or "00"
    end_minute = end_minute or "00"
    try:
        start_value = int(start_hour)
        end_value = int(end_hour)
        if (start_meridiem or "").lower() == "pm" and start_value < 12:
            start_value += 12
        if (start_meridiem or "").lower() == "am" and start_value == 12:
            start_value = 0
        if (end_meridiem or "").lower() == "pm" and end_value < 12:
            end_value += 12
        if (end_meridiem or "").lower() == "am" and end_value == 12:
            end_value = 0
        start = f"{start_value:02d}:{start_minute}"
        end = f"{end_value:02d}:{end_minute}"
        datetime.strptime(start, "%H:%M")
        datetime.strptime(end, "%H:%M")
        return f"{start}-{end}"
    except (ValueError, TypeError):
        return None


def missing_fields(request_type: str, payload: dict) -> list[str]:
    common = ["name", "date"]
    missing = [field for field in common if not payload.get(field)]
    if request_type == "leave_substitution":
        for field in ["leave_type", "substitution"]:
            if not payload.get(field):
                missing.append(field)
        if payload.get("leave_duration") == "multiple" and not payload.get("leave_to"):
            missing.append("leave_to")
        classes = payload.get("affected_classes") or []
        if not classes or any(not all(cls.get(key) for key in ("time", "subject", "semester", "section")) for cls in classes):
            missing.append("affected_classes")
    elif request_type == "av_support":
        for field in ["start_time", "end_time", "room", "support_category"]:
            if not payload.get(field):
                missing.append(field)
    elif request_type == "extra_tutorial":
        for field in ["start_time", "end_time", "subject", "semester", "section", "room", "mode", "topic"]:
            if not payload.get(field):
                missing.append(field)
    return missing


QUESTIONS = {
    "name": "What is the lecturer/requester name?",
    "date": "What is the request date (YYYY-MM-DD)?",
    "leave_type": "Which leave type should be used (casual, medical, earned or duty)?",
    "affected_classes": "Please add the affected class details (time, subject, semester and section).",
    "substitution": "Which substitute employee ID should be used, or enter system_assign?",
    "start_time": "What start time is required (HH:mm)?",
    "end_time": "What end time is required (HH:mm)?",
    "room": "Which room or location should be used?",
    "support_category": "What support category is required (equipment, technician, equipment_and_technician or room_support)?",
    "subject": "Which subject/course is this for?",
    "semester": "Which semester is this for?",
    "section": "Which section or batch is this for?",
    "mode": "Which mode should be used (offline, online or hybrid)?",
    "topic": "What topic or purpose is the tutorial for?",
    "leave_to": "What is the final leave date (YYYY-MM-DD)?",
}


def validate_payload(request_type: str, payload: dict) -> list[str]:
    errors = []
    if payload.get("date"):
        try:
            date.fromisoformat(payload["date"])
        except ValueError:
            errors.append("date must use YYYY-MM-DD")
    if payload.get("leave_duration") == "multiple" and payload.get("leave_to"):
        try:
            if date.fromisoformat(payload["leave_to"]) < date.fromisoformat(payload["date"]):
                errors.append("leave_to cannot be before date")
        except ValueError:
            errors.append("leave_to must use YYYY-MM-DD")
    if request_type == "leave_substitution":
        if payload.get("leave_type") not in LEAVE_TYPES:
            errors.append("invalid leave_type")
        for index, cls in enumerate(payload.get("affected_classes", [])):
            raw_time = cls.get("time", "")
            if raw_time and "-" not in raw_time:
                errors.append(f"affected_classes[{index}] time must use HH:mm-HH:mm")
            elif raw_time:
                start, end = [part.strip() for part in raw_time.split("-", 1)]
                try:
                    datetime.strptime(start, "%H:%M")
                    datetime.strptime(end, "%H:%M")
                    if start >= end:
                        errors.append(f"affected_classes[{index}] start time must be before end time")
                except ValueError:
                    errors.append(f"affected_classes[{index}] time must use HH:mm-HH:mm")
    if request_type == "av_support":
        for key in ("start_time", "end_time"):
            if payload.get(key):
                try:
                    datetime.strptime(payload[key], "%H:%M")
                except ValueError:
                    errors.append(f"{key} must use HH:mm")
        if payload.get("start_time") and payload.get("end_time") and payload["start_time"] >= payload["end_time"]:
            errors.append("start_time must be before end_time")
    if request_type == "extra_tutorial":
        for key in ("start_time", "end_time"):
            if payload.get(key):
                try:
                    datetime.strptime(payload[key], "%H:%M")
                except ValueError:
                    errors.append(f"{key} must use HH:mm")
        if payload.get("start_time") and payload.get("end_time") and payload["start_time"] >= payload["end_time"]:
            errors.append("start_time must be before end_time")
    for key in ("start_time", "end_time"):
        if payload.get(key):
            try:
                datetime.strptime(payload[key], "%H:%M")
            except ValueError:
                errors.append(f"{key} must use HH:mm")
    if payload.get("start_time") and payload.get("end_time") and payload["start_time"] >= payload["end_time"]:
        errors.append("start_time must be before end_time")
    return errors


def availability(request_type: str, payload: dict) -> dict:
    if request_type == "leave_substitution":
        substitute = payload.get("substitution")
        if substitute in {"system_assign", "hod_assign"}:
            for id, data in SUBSTITUTES.items():
                if not data["conflicts"]:
                    return {"available": True, "substitute": id}
            return {"available": False, "conflicts": [{"reason": "No available substitute"}]}
        if substitute not in SUBSTITUTES:
            return {"available": False, "conflicts": [{"reason": "Unknown substitute"}]}
        conflicts = [
            {"date": d, "time": f"{s}-{e}", "reason": "Timetable conflict"}
            for d, s, e in SUBSTITUTES[substitute]["conflicts"]
            if d == payload.get("date")
        ]
        return {"available": not conflicts, "conflicts": conflicts}
    if request_type == "av_support":
        unavailable = [code for code in payload.get("equipment", []) if AV_RESOURCES.get(code) is False]
        unknown = [code for code in payload.get("equipment", []) if code not in AV_RESOURCES]
        if unavailable or unknown:
            return {"available": False, "conflicts": [{"resource": code, "reason": "Unavailable"} for code in unavailable + unknown]}
        return {"available": True, "conflicts": []}
    return {"available": True, "conflicts": []}


def neon_substitute_availability(substitute_id: str, leave_date: str, affected_classes: list[dict]) -> dict:
    if not isinstance(store, NeonDraftStore):
        return availability("leave_substitution", {"substitution": substitute_id, "date": leave_date})
    conflicts = []
    try:
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT active, name FROM substitutes WHERE id = %s", (substitute_id,))
                substitute = cursor.fetchone()
                if not substitute:
                    return {"available": False, "substitute": substitute_id, "conflicts": [{"reason": "Unknown substitute"}]}
                if not substitute[0]:
                    return {"available": False, "substitute": substitute_id, "conflicts": [{"reason": "Substitute is inactive"}]}
                cursor.execute(
                    "SELECT 1 FROM substitute_leaves WHERE substitute_id = %s AND leave_date = %s AND status != 'cancelled'",
                    (substitute_id, leave_date),
                )
                if cursor.fetchone():
                    conflicts.append({"date": leave_date, "reason": "Substitute is on leave"})
                for cls in affected_classes:
                    raw_time = cls.get("time", "")
                    if "-" not in raw_time:
                        continue
                    start_time, end_time = [value.strip() for value in raw_time.split("-", 1)]
                    cursor.execute(
                        "SELECT 1 FROM timetable WHERE lecturer_id = %s AND class_date = %s "
                        "AND start_time < %s::time AND end_time > %s::time",
                        (substitute_id, leave_date, end_time, start_time),
                    )
                    if cursor.fetchone():
                        conflicts.append({"date": leave_date, "time": raw_time, "reason": "Timetable conflict"})
                    cursor.execute(
                        "SELECT 1 FROM substitute_assignments sa "
                        "JOIN timetable t ON t.id = sa.timetable_id "
                        "WHERE sa.substitute_id = %s AND sa.class_date = %s "
                        "AND t.start_time < %s::time AND t.end_time > %s::time",
                        (substitute_id, leave_date, end_time, start_time),
                    )
                    if cursor.fetchone():
                        conflicts.append({"date": leave_date, "time": raw_time, "reason": "Existing substitute assignment conflict"})
    except Exception as exc:
        return {"available": False, "conflicts": [{"reason": f"Availability check failed: {type(exc).__name__}"}]}
    return {"available": not conflicts, "substitute": substitute_id, "conflicts": conflicts}


def erp_payload(request_type: str, payload: dict) -> dict:
    if request_type == "leave_substitution":
        return {
            "name": payload.get("name", ""),
            "leave_type": payload.get("leave_type", ""),
            "date": payload.get("date", ""),
            "affected_classes": [
                f"{payload.get('date')} {cls.get('time')} | {cls.get('subject')} | Semester {cls.get('semester')} {cls.get('section')} | {cls.get('room', '')}"
                for cls in payload.get("affected_classes", [])
            ],
            "substitution": payload.get("substitution", ""),
        }
    return payload


def groq_question(missing_field: str | None, fallback: str) -> str:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key or Groq is None or not missing_field:
        return fallback
    try:
        client = Groq(api_key=api_key)
        response = client.chat.completions.create(
            model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
            messages=[
                {"role": "system", "content": "Ask one concise question for the requested field. Do not decide policy or invent values."},
                {"role": "user", "content": f"Field: {missing_field}. Deterministic question: {fallback}"},
            ],
            temperature=0,
            max_tokens=300,
        )
        text = response.choices[0].message.content
        return text.strip() if text else fallback
    except Exception:
        return fallback


SYSTEM_PROMPT = (
    "You are a concise lecturer-request assistant. Ask for only the missing field requested "
    "by the backend. Never invent dates, names, policies, availability or ERP results."
)


def groq_extract(answer: str, missing_field: str) -> tuple[Any, float]:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key or Groq is None:
        return None, 0.0
    try:
        client = Groq(api_key=api_key)
        response = client.chat.completions.create(
            model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT + " Return only JSON: {\"value\": <value>, \"confidence\": <0-1>}."},
                {"role": "user", "content": f"Missing field: {missing_field}\nLecturer answer: {answer}"},
            ],
            temperature=0,
            max_tokens=500,
            response_format={"type": "json_object"},
        )
        text = response.choices[0].message.content or "{}"
        parsed = json.loads(text)
        confidence = float(parsed.get("confidence", 0))
        return parsed.get("value"), confidence
    except Exception:
        return None, 0.0


def database_chat_context() -> str:
    if not isinstance(store, NeonDraftStore):
        return "Database unavailable in this environment; do not claim live availability."
    try:
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT id, name, active FROM substitutes WHERE active = TRUE ORDER BY name")
                substitutes = cursor.fetchall()
        names = ", ".join(f"{r[1]} ({r[0]})" for r in substitutes)
        return f"Available substitute records: {names or 'none'}."
    except Exception:
        return "Database could not be queried; do not claim live availability."


def plain_text_response(text: str) -> str:
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    text = re.sub(r"(?m)^#{1,6}\s*", "", text)
    text = re.sub(r"(?m)^\s*[-*+]\s+", "", text)
    text = text.replace("**", "").replace("__", "")
    return "\n".join(line.rstrip() for line in text.strip().splitlines()).strip()


def groq_chat_reply(message: str, history: list[dict[str, str]] | None = None) -> str:
    api_key = os.getenv("GROQ_API_KEY")
    context = database_chat_context()
    if not api_key or Groq is None:
        return "AI is not connected: GROQ_API_KEY is not configured in the server environment. No simulated reply is available."
    try:
        client = Groq(api_key=api_key)
        system_prompt = (
            "You are the university lecturer request assistant. Identify the request type first. "
            "For leave/substitution, ask only for information needed for that leave application: "
            "lecturer name, leave type, date or date range, affected class/session details (course or subject, "
            "semester, section, date/time, room), and substitute preference or HOD assignment. "
            "If the lecturer says a substitute is unknown or HOD should assign, do not ask for a substitute name. "
            "Do not ask about AV equipment or tutorial support unless the lecturer explicitly asks for AV/classroom "
            "support or extra tutorial hours. "
            "If a time range appears ambiguous or reversed, ask the lecturer to confirm the start and end times. "
            "For AV/classroom support, ask only date, start/end time, room/location, support category and equipment. "
            "For extra tutorial hours, ask only date, time, subject, semester, section/batch, room, mode and topic. "
            "Ask one short question at a time or at most three concise questions when independent. "
            "Use plain sentences, not Markdown, tables, field templates or bold text. "
            "Never say that a substitute has been assigned or a leave has been approved. "
            "When the lecturer confirms a complete application is ready, say: "
            "Your application has been submitted to the HOD. Please keep checking for updates. "
            "Do not invent availability, timetable data, substitute assignment or approval. "
            "Use database context only when describing records that are actually available: " + context
        )
        messages = [{"role": "system", "content": system_prompt}]
        for item in (history or [])[-12:]:
            role = item.get("role")
            content = item.get("content")
            if role in {"user", "assistant"} and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": message})
        response = client.chat.completions.create(
            model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
            messages=messages,
            temperature=0,
            max_tokens=500,
            reasoning_effort="low",
        )
        content = plain_text_response(response.choices[0].message.content or "")
        return content or "The AI response was empty. Please retry or provide the missing request details."
    except Exception:
        return "The AI provider is temporarily unavailable. Please provide the missing request details in text."


def groq_extract_application(messages: list[dict[str, str]]) -> dict:
    api_key = os.getenv("GROQ_API_KEY")
    transcript = "\n".join(f"{m.get('role')}: {m.get('content')}" for m in messages[-20:])
    if not api_key or Groq is None:
        return {}
    try:
        client = Groq(api_key=api_key)
        response = client.chat.completions.create(
            model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
            messages=[
                {"role": "system", "content":                 "Extract a leave application as JSON only. Keys: name, leave_type, date, leave_duration, leave_to, affected_classes (array of time, subject, semester, section, room), substitution. Convert dates to YYYY-MM-DD and class times to 24-hour HH:mm-HH:mm. Use hod_assign if HOD should assign or no substitute was suggested. Unknown values should be null or []. Do not include markdown."},
                {"role": "user", "content": transcript},
            ],
            temperature=0,
            max_tokens=800,
            reasoning_effort="low",
            response_format={"type": "json_object"},
        )
        return json.loads(response.choices[0].message.content or "{}")
    except Exception:
        pass

    text = "\n".join(str(m.get("content", "")) for m in messages)
    name_match = re.search(r"(?:my name is|name[:\s]+)\s*([A-Za-z][A-Za-z .'-]{1,40})", text, re.I)
    date_match = re.search(r"(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{4})", text, re.I)
    months = {"jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,"jul":7,"aug":8,"sep":9,"oct":10,"nov":11,"dec":12}
    leave_type_match = re.search(r"\b(casual|sick|medical|earned|duty)\b", text, re.I)
    time_match = re.search(r"(\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*(?:-|to)\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)?)", text, re.I)
    semester_match = re.search(r"(\d+(?:st|nd|rd|th)?\s*semester|semester\s*\d+)", text, re.I)
    section_match = re.search(r"([A-Za-z])[\s-]*(?:section)", text, re.I)
    if not section_match:
        section_match = re.search(r"section\s*([A-Za-z])", text, re.I)
    room_match = re.search(r"\b(?:in\s+)?(LH\s*[_-]?\s*\d+[A-Za-z]*)\b", text, re.I)
    subject_match = re.search(r"(Science|[A-Z]{2,}\d{3})", text, re.I)
    parsed_date = None
    if date_match:
        parsed_date = f"{int(date_match.group(3)):04d}-{months[date_match.group(2)[:3].lower()]:02d}-{int(date_match.group(1)):02d}"
    affected = []
    if time_match:
        affected.append({
            "time": time_match.group(1).replace(" ", ""),
            "subject": subject_match.group(1) if subject_match else "",
            "semester": re.sub(r"\D", "", semester_match.group(1)) if semester_match else "",
            "section": (section_match.group(1).upper() if section_match else ""),
            "room": re.sub(r"\s+", "", room_match.group(1)) if room_match else "",
        })
    return {
        "name": name_match.group(1).strip() if name_match else None,
        "leave_type": leave_type_match.group(1).lower() if leave_type_match else None,
        "date": parsed_date,
        "leave_duration": "single",
        "leave_to": None,
        "affected_classes": affected,
        "substitution": "hod_assign" if re.search(r"hod|no substitute|no suggestion", text, re.I) else None,
    }


def parse_affected_classes(answer: str) -> list[dict] | None:
    text = str(answer)
    time_match = re.search(r"(\d{1,2}:\d{2})\s*(?:-|to)\s*(\d{1,2}:\d{2})", text, re.I)
    subject_match = re.search(r"\b([A-Z]{2,}\d{2,}|[A-Z]{2,}\s+\d{3})\b", text, re.I)
    semester_match = re.search(r"(?:semester|sem)\s*(\d+)", text, re.I)
    section_match = re.search(r"section\s*([A-Za-z0-9]+)", text, re.I)
    if not time_match:
        return None
    subject = subject_match.group(1).strip() if subject_match else None
    if not subject or not semester_match or not section_match:
        return None
    return [{
        "time": f"{time_match.group(1)}-{time_match.group(2)}",
        "subject": subject,
        "semester": semester_match.group(1),
        "section": section_match.group(1).upper(),
    }]


@app.get("/health")
def health():
    return {
        "status": "ok",
        "database": "neon" if isinstance(store, NeonDraftStore) and startup_database_error is None else "memory",
        "database_error": startup_database_error if isinstance(store, DraftStore) and startup_database_error else None,
        "groq_configured": bool(os.getenv("GROQ_API_KEY")),
        "groq_model": os.getenv("GROQ_MODEL") if os.getenv("GROQ_API_KEY") else None,
    }


@app.get("/api/v1/substitutes")
def list_substitutes():
    if isinstance(store, NeonDraftStore):
        try:
            with store.connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT id, name, active FROM substitutes WHERE active = TRUE ORDER BY name")
                    rows = cursor.fetchall()
            return [{"id": row[0], "name": row[1], "active": row[2]} for row in rows]
        except Exception as exc:
            raise HTTPException(503, f"Could not load substitutes: {type(exc).__name__}")
    return [
        {"id": "EMP1102", "name": "Dr. A", "active": True},
        {"id": "EMP1117", "name": "Dr. B", "active": True},
    ]


@app.post("/api/v1/substitutes/check")
def check_substitute(data: dict):
    substitute_id = data.get("substitute_id")
    leave_date = data.get("date")
    classes = data.get("affected_classes") or []
    if not substitute_id or not leave_date:
        raise HTTPException(422, "substitute_id and date are required")
    if substitute_id == "hod_assign":
        return {"available": True, "substitute": "HOD assignment", "conflicts": [],
                "note": "HOD will assign an available substitute."}
    return neon_substitute_availability(substitute_id, leave_date, classes)


@app.post("/api/v1/drafts/analyze")
def analyze_draft(data: DraftInput):
    if data.request_type not in VALID_TYPES:
        raise HTTPException(422, "Unknown request_type")
    payload = normalize_payload(data.request_type, data.payload)
    missing = missing_fields(data.request_type, payload)
    errors = validate_payload(data.request_type, payload)
    if errors:
        raise HTTPException(422, detail={"errors": errors})
    draft = store.create(data.request_type, payload)
    draft = store.set_state(draft["id"], "collecting" if missing else "ready_for_confirmation", missing)
    draft["missing_fields"] = missing
    draft["question"] = QUESTIONS.get(missing[0], "Please review and confirm the request.") if missing else "Please review and confirm the request."
    return draft


@app.get("/api/v1/drafts/{draft_id}")
def get_draft(draft_id: str):
    draft = store.get(draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found")
    return draft


@app.patch("/api/v1/drafts/{draft_id}")
def edit_draft(draft_id: str, data: DraftInput):
    draft = store.get(draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found")
    payload = normalize_payload(draft["request_type"], data.payload)
    errors = validate_payload(draft["request_type"], payload)
    if errors:
        raise HTTPException(422, detail={"errors": errors})
    draft = store.update(draft_id, payload)
    missing = missing_fields(draft["request_type"], payload)
    draft = store.set_state(draft_id, "collecting" if missing else "ready_for_confirmation", missing)
    draft["missing_fields"] = missing
    return draft


@app.delete("/api/v1/drafts/{draft_id}")
def cancel_draft(draft_id: str):
    draft = store.get(draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found")
    return store.set_state(draft_id, "cancelled", draft.get("missing_fields", []))


@app.post("/api/v1/drafts/{draft_id}/chat")
def chat(draft_id: str, data: ChatInput):
    draft = store.get(draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found")
    payload = draft["payload"]
    missing = missing_fields(draft["request_type"], payload)
    field = missing[0] if missing else None
    answer = data.message.strip()
    if field:
        if field == "affected_classes":
            parsed = parse_affected_classes(answer)
            if parsed:
                payload["affected_classes"] = parsed
            else:
                extracted, confidence = groq_extract(answer, field)
                if isinstance(extracted, list) and confidence >= 0.6:
                    payload["affected_classes"] = extracted
                elif isinstance(extracted, dict) and confidence >= 0.6:
                    payload["affected_classes"] = [extracted]
                else:
                    payload["affected_classes"] = []
        elif field == "substitution":
            extracted, confidence = groq_extract(answer, field)
            if extracted is not None and confidence >= 0.6:
                answer = extracted
            text = str(answer)
            lowered = text.lower()
            if "hod" in lowered:
                payload[field] = "hod_assign"
            elif "system" in lowered:
                payload[field] = "system_assign"
            else:
                payload[field] = text
        else:
            extracted, confidence = groq_extract(answer, field)
            if extracted is not None and confidence >= 0.6:
                answer = extracted
            payload[field] = answer
    updated = store.update(draft_id, payload)
    remaining = missing_fields(draft["request_type"], payload)
    updated = store.set_state(draft_id, "collecting" if remaining else "ready_for_confirmation", remaining)
    updated["missing_fields"] = remaining
    updated["question"] = groq_question(remaining[0], QUESTIONS.get(remaining[0], "Please review and confirm the request.")) if remaining else "Please review and confirm the request."
    return updated


@app.post("/api/v1/drafts/{draft_id}/availability")
def check_availability(draft_id: str):
    draft = store.get(draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found")
    payload = draft["payload"]
    substitute = payload.get("substitution")
    if draft["request_type"] == "leave_substitution" and substitute not in {"hod_assign", "system_assign"}:
        result = neon_substitute_availability(substitute, payload.get("date"), payload.get("affected_classes") or [])
    elif substitute == "hod_assign":
        result = {"available": True, "substitute": "HOD assignment", "conflicts": []}
    else:
        result = availability(draft["request_type"], payload)
    store.set_state(draft_id, "conflict" if not result["available"] else "ready_for_confirmation", draft.get("missing_fields", []))
    return result


@app.post("/api/v1/drafts/{draft_id}/submit")
def submit(draft_id: str, idempotency_key: str):
    draft = store.get(draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found")
    missing = missing_fields(draft["request_type"], draft["payload"])
    if missing:
        raise HTTPException(422, detail={"missing_fields": missing})
    payload_for_check = draft["payload"]
    substitute = payload_for_check.get("substitution")
    if draft["request_type"] == "leave_substitution" and substitute not in {"hod_assign", "system_assign"}:
        check = neon_substitute_availability(substitute, payload_for_check.get("date"), payload_for_check.get("affected_classes") or [])
    elif substitute == "hod_assign":
        check = {"available": True}
    else:
        check = availability(draft["request_type"], payload_for_check)
    if not check["available"]:
        raise HTTPException(409, detail={"conflicts": check.get("conflicts", [])})
    if idempotency_key in submitted_keys:
        return {"status": "duplicate", "request_id": str(uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key))}
    submitted_keys.add(idempotency_key)
    request_id = str(uuid.uuid4())
    payload = erp_payload(draft["request_type"], draft["payload"])
    status = "pending_hod" if substitute == "hod_assign" else "submitted"
    store.set_state(draft_id, status, draft.get("missing_fields", []))
    memory_requests[request_id] = {
        "id": request_id, "draft_id": draft_id, "request_type": draft["request_type"],
        "payload": payload, "status": status, "created_at": datetime.now().isoformat(),
    }
    erp_reference = f"MVP-{request_id[:8]}"
    erp_base_url = os.getenv("ERP_BASE_URL")
    if erp_base_url:
        headers = {}
        if os.getenv("ERP_API_KEY"):
            headers["Authorization"] = f"Bearer {os.getenv('ERP_API_KEY')}"
        try:
            response = httpx.post(f"{erp_base_url.rstrip('/')}/api/v1/erp/lecturer/leave-substitution",
                                  json=payload, headers=headers, timeout=15)
            response.raise_for_status()
            erp_reference = response.json().get("erp_reference", erp_reference)
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"ERP request failed: {type(exc).__name__}")
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO requests (id, draft_id, request_type, payload, status, erp_reference, idempotency_key) "
                    "VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)",
                    (request_id, draft_id, draft["request_type"], json.dumps(payload),
                     status, erp_reference, idempotency_key),
                )
    return {"status": status, "request_id": request_id, "erp_reference": erp_reference,
            "erp_payload": payload, "mode": "live_erp" if erp_base_url else "mock"}


@app.post("/api/v1/erp/lecturer/leave-substitution")
def mock_erp(payload: dict):
    return {"status": "accepted", "erp_reference": f"ERP-{uuid.uuid4().hex[:8]}"}


class ChatMessageInput(BaseModel):
    message: str


@app.get("/api/v1/chat/sessions")
def list_chat_sessions():
    if isinstance(store, NeonDraftStore):
        try:
            with store.connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT id, title, updated_at FROM chat_sessions ORDER BY updated_at DESC")
                    rows = cursor.fetchall()
            return [{"id": str(r[0]), "title": r[1], "updated_at": r[2].isoformat()} for r in rows]
        except Exception as exc:
            raise HTTPException(503, f"Could not load chats: {type(exc).__name__}")
    return [{"id": k, "title": v["title"], "updated_at": v["updated_at"]} for k, v in
            sorted(memory_chats.items(), key=lambda item: item[1]["updated_at"], reverse=True)]


@app.post("/api/v1/chat/sessions")
def create_chat_session():
    session_id = str(uuid.uuid4())
    session = {"id": session_id, "title": "New request", "messages": [],
               "created_at": datetime.now().isoformat(), "updated_at": datetime.now().isoformat()}
    memory_chats[session_id] = session
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO chat_sessions (id, lecturer_id, title) VALUES (%s, %s, %s)",
                    (session_id, os.getenv("MOCK_LECTURER_ID"), "New request"),
                )
    return session


@app.get("/api/v1/chat/sessions/{session_id}")
def get_chat_session(session_id: str):
    if isinstance(store, NeonDraftStore):
        try:
            with store.connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT role, content, created_at FROM chat_messages WHERE session_id = %s ORDER BY created_at", (session_id,))
                    rows = cursor.fetchall()
            return {"id": session_id, "messages": [{"role": r[0], "content": r[1]} for r in rows]}
        except Exception as exc:
            raise HTTPException(503, f"Could not load chat: {type(exc).__name__}")
    session = memory_chats.get(session_id)
    if not session:
        raise HTTPException(404, "Chat session not found")
    return session


@app.post("/api/v1/chat/sessions/{session_id}/messages")
def send_chat_message(session_id: str, data: ChatMessageInput):
    history: list[dict[str, str]] = []
    if isinstance(store, NeonDraftStore):
        try:
            with store.connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT role, content FROM chat_messages WHERE session_id = %s ORDER BY created_at DESC LIMIT 12",
                        (session_id,),
                    )
                    rows = cursor.fetchall()
            history = [{"role": r[0], "content": r[1]} for r in reversed(rows)]
        except Exception:
            history = []
    else:
        history = list(memory_chats.get(session_id, {}).get("messages", []))
    lower = data.message.lower()
    if any(phrase in lower for phrase in ("submit the application", "submit application", "submit my request", "submit request")):
        try:
            submitted = submit_chat_application(session_id)
            reply = submitted["message"]
        except HTTPException as exc:
            reply = "I could not submit yet. " + str(exc.detail)
    if any(phrase in lower for phrase in ("delete this chat", "delete chat", "remove this chat")):
        delete_chat_session(session_id)
        return {"reply": "This chat and its conversation have been deleted.", "deleted": True}
    elif any(phrase in lower for phrase in ("cancel the application", "cancel application", "cancel my request")):
        cancelled = cancel_chat_application(session_id)
        reply = "The application in this chat has been cancelled." if cancelled["status"] == "cancelled" else cancelled["message"]
    elif not any(phrase in lower for phrase in ("submit the application", "submit application", "submit my request", "submit request")):
        reply = groq_chat_reply(data.message, history)
    now = datetime.now().isoformat()
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO chat_messages (id, session_id, role, content) VALUES (%s, %s, 'user', %s), (%s, %s, 'assistant', %s)",
                    (str(uuid.uuid4()), session_id, data.message, str(uuid.uuid4()), session_id, reply),
                )
                cursor.execute(
                    "UPDATE chat_sessions SET title = LEFT(%s, 60), updated_at = NOW() WHERE id = %s",
                    (data.message, session_id),
                )
    else:
        session = memory_chats.setdefault(session_id, {"id": session_id, "title": "New request", "messages": [],
                                                        "created_at": now, "updated_at": now})
        session["messages"].append({"role": "user", "content": data.message})
        session["messages"].append({"role": "assistant", "content": reply})
        if session["title"] == "New request":
            session["title"] = data.message[:60]
        session["updated_at"] = now
    return {"reply": reply}


@app.delete("/api/v1/chat/sessions/{session_id}")
def delete_chat_session(session_id: str):
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM chat_sessions WHERE id = %s", (session_id,))
    else:
        memory_chats.pop(session_id, None)
    return {"status": "deleted", "session_id": session_id}


@app.post("/api/v1/chat/sessions/{session_id}/cancel")
def cancel_chat_application(session_id: str):
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE requests r SET status = 'cancelled' "
                    "FROM chat_sessions c WHERE c.id = %s AND r.draft_id = c.draft_id "
                    "RETURNING r.id",
                    (session_id,),
                )
                row = cursor.fetchone()
        if not row:
            return {"status": "no_application", "message": "There is no submitted application in this chat to cancel."}
        return {"status": "cancelled", "request_id": str(row[0])}
    session = memory_chats.get(session_id)
    request_id = session.get("request_id") if session else None
    if not request_id or request_id not in memory_requests:
        return {"status": "no_application", "message": "There is no submitted application in this chat to cancel."}
    memory_requests[request_id]["status"] = "cancelled"
    return {"status": "cancelled", "request_id": request_id}


@app.post("/api/v1/chat/sessions/{session_id}/submit")
def submit_chat_application(session_id: str):
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT role, content FROM chat_messages WHERE session_id = %s ORDER BY created_at", (session_id,))
                messages = [{"role": r[0], "content": r[1]} for r in cursor.fetchall()]
    else:
        messages = list(memory_chats.get(session_id, {}).get("messages", []))
    extracted = groq_extract_application(messages)
    if not extracted:
        raise HTTPException(422, "The application details could not be extracted. Please provide the missing fields clearly.")
    payload = normalize_payload("leave_substitution", {
        "name": extracted.get("name"),
        "leave_type": extracted.get("leave_type"),
        "date": extracted.get("date"),
        "leave_duration": extracted.get("leave_duration") or "single",
        "leave_to": extracted.get("leave_to"),
        "affected_classes": extracted.get("affected_classes") or [],
        "substitution": extracted.get("substitution") or "hod_assign",
    })
    missing = missing_fields("leave_substitution", payload)
    errors = validate_payload("leave_substitution", payload)
    if missing or errors:
        raise HTTPException(422, detail={"missing_fields": missing, "errors": errors})
    draft = store.create("leave_substitution", payload)
    draft = store.set_state(draft["id"], "ready_for_confirmation", [])
    result = submit(draft["id"], f"chat-{session_id}")
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE chat_sessions SET draft_id = %s WHERE id = %s", (draft["id"], session_id))
    else:
        session = memory_chats.setdefault(session_id, {})
        session["draft_id"] = draft["id"]
        session["request_id"] = result["request_id"]
    return {
        "status": "pending_hod",
        "request_id": result["request_id"],
        "message": "Your application has been submitted to the HOD. Please keep checking for updates.",
    }


@app.get("/api/v1/requests")
def list_requests():
    if isinstance(store, NeonDraftStore):
        try:
            with store.connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT id, request_type, payload, status, erp_reference, created_at FROM requests ORDER BY created_at DESC")
                    rows = cursor.fetchall()
            return [{"id": str(r[0]), "request_type": r[1], "payload": r[2], "status": r[3],
                     "erp_reference": r[4], "created_at": r[5].isoformat()} for r in rows]
        except Exception as exc:
            raise HTTPException(503, f"Could not load requests: {type(exc).__name__}")
    return list(memory_requests.values())[::-1]


@app.patch("/api/v1/requests/{request_id}/status")
def update_request_status(request_id: str, status: str):
    if status not in {"pending_hod", "approved", "rejected", "cancelled"}:
        raise HTTPException(422, "Invalid request status")
    if isinstance(store, NeonDraftStore):
        with store.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE requests SET status = %s WHERE id = %s", (status, request_id))
                cursor.execute(
                    "INSERT INTO notifications (id, lecturer_id, request_id, message) "
                    "SELECT %s, %s, %s, %s",
                    (str(uuid.uuid4()), os.getenv("MOCK_LECTURER_ID"), request_id,
                     f"Your request {request_id} was {status.replace('_', ' ')}."),
                )
    else:
        if request_id not in memory_requests:
            raise HTTPException(404, "Request not found")
        memory_requests[request_id]["status"] = status
        memory_notifications.append({
            "id": str(uuid.uuid4()), "request_id": request_id, "status": status,
            "message": f"Your request was {status.replace('_', ' ')}.",
            "created_at": datetime.now().isoformat(),
        })
    return {"request_id": request_id, "status": status}


@app.get("/api/v1/notifications")
def list_notifications():
    if isinstance(store, NeonDraftStore):
        try:
            with store.connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT id, request_id, message, read, created_at FROM notifications ORDER BY created_at DESC")
                    rows = cursor.fetchall()
            return [{"id": str(r[0]), "request_id": str(r[1]) if r[1] else None, "message": r[2],
                     "read": r[3], "created_at": r[4].isoformat()} for r in rows]
        except Exception as exc:
            raise HTTPException(503, f"Could not load notifications: {type(exc).__name__}")
    return memory_notifications[::-1]


@app.post("/api/v1/av-support/analyze")
def av_analyze(data: dict):
    payload = normalize_payload("av_support", data)
    draft = store.create("av_support", payload)
    missing = missing_fields("av_support", payload)
    draft = store.set_state(draft["id"], "collecting" if missing else "ready_for_confirmation", missing)
    draft["missing_fields"] = missing
    return draft


@app.post("/api/v1/tutorial/analyze")
def tutorial_analyze(data: dict):
    payload = normalize_payload("extra_tutorial", data)
    draft = store.create("extra_tutorial", payload)
    missing = missing_fields("extra_tutorial", payload)
    draft = store.set_state(draft["id"], "collecting" if missing else "ready_for_confirmation", missing)
    draft["missing_fields"] = missing
    return draft


app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def index():
    return FileResponse("static/index.html")
