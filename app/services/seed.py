"""The category list a new book starts with. Editable in the app afterwards."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import IN, OUT, Category

# name -> (keywords, children). Keywords match item names on the till's report.
STARTER: dict[str, list[tuple[str, str, list[tuple[str, str]]]]] = {
    IN: [
        ("Entrance", "entrance", [("Morning", "morning"), ("Evening", "evening, night")]),
        (
            "Rentals",
            "rent",
            [
                ("Kubo", "kubo, cottage"),
                ("Tents", "tent"),
                ("Umbrellas and tables", "umbrella, table"),
                ("Videoke", "videoke, karaoke"),
            ],
        ),
        (
            "Kiosk (Restaurant)",
            "kiosk",
            [("Fish and chips", "fish"), ("Burger fries", "burger, fries"), ("Halo-halo", "halo")],
        ),
        ("Resort Store", "softdrink, soft drink, drinks, store", []),
        ("Other income", "", []),
    ],
    OUT: [
        ("Resort Store", "", []),
        ("Food", "", [("Employees", ""), ("Personal", "")]),
        ("Resort Expenses", "", [("Chlorine for Pool", ""), ("Appliances", "")]),
        ("Utilities", "", []),
        (
            "Kiosk (Restaurant)",
            "",
            [("Fish and chips", ""), ("Burger fries", ""), ("Halo-halo", "")],
        ),
        ("Gasoline and car", "", []),
        ("Wages", "", []),
        ("Other expenses", "", []),
    ],
}


def seed_categories(session: Session) -> None:
    if session.scalar(select(func.count()).select_from(Category)):
        return
    for kind, groups in STARTER.items():
        for index, (name, keywords, children) in enumerate(groups):
            parent = Category(kind=kind, name=name, keywords=keywords, position=index)
            parent.children = [
                Category(kind=kind, name=child, keywords=words, position=n)
                for n, (child, words) in enumerate(children)
            ]
            session.add(parent)
    session.commit()
