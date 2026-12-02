"""Seed sample DIU class/lab templates and daily flexible study/meal templates."""

from sqlmodel import Session, select

from backend.app.core.database import engine
from backend.app.domains.schedule.models import RoutineTemplate

SAMPLE_TEMPLATES: list[dict[str, object]] = [
    # Fixed DIU classes & labs (flexible=False)
    {
        "title": "Algorithms Lecture",
        "course_or_tag": "CSE221",
        "day_of_week": 0,  # Monday
        "start_time": "08:30",
        "end_time": "10:00",
        "location": "AB4-502",
        "category": "academic",
        "flexible": False,
        "priority": 5,
    },
    {
        "title": "Database Systems Lab",
        "course_or_tag": "CSE312",
        "day_of_week": 0,  # Monday
        "start_time": "11:30",
        "end_time": "13:00",
        "location": "KT-204",
        "category": "academic",
        "flexible": False,
        "priority": 5,
    },
    {
        "title": "Operating Systems Lecture",
        "course_or_tag": "CSE321",
        "day_of_week": 2,  # Wednesday
        "start_time": "10:00",
        "end_time": "11:30",
        "location": "AB4-305",
        "category": "academic",
        "flexible": False,
        "priority": 5,
    },
    {
        "title": "Software Engineering Lab",
        "course_or_tag": "CSE412",
        "day_of_week": 3,  # Thursday
        "start_time": "14:00",
        "end_time": "16:00",
        "location": "KT-301",
        "category": "academic",
        "flexible": False,
        "priority": 5,
    },
    # Flexible daily study & meal templates (flexible=True)
    {
        "title": "Morning Deep Study",
        "course_or_tag": "DSA",
        "day_of_week": 0,  # Monday
        "start_time": "10:15",
        "end_time": "11:15",
        "location": "Home Desk",
        "category": "study",
        "flexible": True,
        "priority": 4,
    },
    {
        "title": "Lunch Break",
        "course_or_tag": "Meal",
        "day_of_week": 0,  # Monday
        "start_time": "13:15",
        "end_time": "14:00",
        "location": "Home",
        "category": "meal",
        "flexible": True,
        "priority": 3,
    },
    {
        "title": "Evening Project Practice",
        "course_or_tag": "FastAPI",
        "day_of_week": 0,  # Monday
        "start_time": "19:00",
        "end_time": "20:30",
        "location": "Home Desk",
        "category": "study",
        "flexible": True,
        "priority": 4,
    },
]


def seed_routine() -> int:
    """Insert sample routine templates idempotently. Returns count of newly added rows."""
    added = 0
    with Session(engine) as session:
        for item in SAMPLE_TEMPLATES:
            existing = session.exec(
                select(RoutineTemplate).where(
                    RoutineTemplate.title == item["title"],
                    RoutineTemplate.day_of_week == item["day_of_week"],
                    RoutineTemplate.start_time == item["start_time"],
                )
            ).first()
            if existing is None:
                session.add(RoutineTemplate(**item))
                added += 1
        if added:
            session.commit()
    return added


if __name__ == "__main__":
    count = seed_routine()
    print(f"Seeded {count} routine template(s).")
