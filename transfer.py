"""Portable, versioned notes and categories. All changes in an import share one transaction."""
import uuid

from library import COLORS, SESSION_ID, Invalid, string

FORMAT = "switchyard-notes"


def export_notes(library):
    with library.connection() as db:
        db.execute("BEGIN")
        categories = [dict(row) for row in db.execute("SELECT name,color FROM collection ORDER BY name")]
        sessions = [dict(row) for row in db.execute("""
            SELECT card.id, card.note, collection.name AS category
            FROM card LEFT JOIN collection ON collection.id=card.collection
            WHERE card.note != '' OR card.collection IS NOT NULL ORDER BY card.id
        """)]
    return {"format": FORMAT, "version": 1, "categories": categories, "sessions": sessions}


def import_notes(library, backup, replace=False):
    if (not isinstance(backup, dict) or backup.get("format") != FORMAT
            or type(backup.get("version")) is not int or backup["version"] != 1
            or not isinstance(backup.get("categories"), list) or not isinstance(backup.get("sessions"), list)
            or type(replace) is not bool):
        raise Invalid("Choose a version 1 Switchyard notes file.")
    categories = {}
    seen = set()
    with library.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for item in backup["categories"]:
            if not isinstance(item, dict) or item.get("color") not in COLORS:
                raise Invalid("Invalid category in notes file.")
            name = string(item.get("name"), 48, "category name")
            if name in categories:
                raise Invalid("Duplicate category in notes file.")
            row = db.execute("SELECT id FROM collection WHERE name=?", (name,)).fetchone()
            cid = row["id"] if row else uuid.uuid4().hex
            if not row:
                db.execute("INSERT INTO collection VALUES (?,?,?)", (cid, name, item["color"]))
            categories[name] = cid
        for item in backup["sessions"]:
            if not isinstance(item, dict):
                raise Invalid("Invalid session in notes file.")
            sid = item.get("id")
            if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid) or sid in seen:
                raise Invalid("Invalid or duplicate session ID in notes file.")
            seen.add(sid)
            note = string(item.get("note"), 4000, "note", empty=True)
            name = item.get("category")
            if name is not None and (not isinstance(name, str) or name not in categories):
                raise Invalid("A session refers to an unknown category.")
            db.execute("""
                INSERT INTO card(id, note, collection) VALUES (?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                note = CASE WHEN card.note='' OR (? AND excluded.note!='') THEN excluded.note ELSE card.note END,
                collection = CASE WHEN ? THEN coalesce(excluded.collection, card.collection)
                                  ELSE coalesce(card.collection, excluded.collection) END
            """, (sid, note, categories.get(name), replace, replace))
    return {"sessions": len(seen), "categories": len(categories)}
