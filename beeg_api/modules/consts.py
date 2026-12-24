"""Shared metadata available on both listings and detail responses."""


def video_metadata(data: dict, key: str) -> dict:
    fields = {}
    tags = data.get("tags")
    if isinstance(tags, list):
        names, owners, people = [], [], []
        for tag in tags:
            if not isinstance(tag, dict) or not isinstance(tag.get("tg_name"), str):
                continue
            name = tag["tg_name"].replace("{", "").replace("}", "").strip()
            if not name:
                continue
            names.append(name)
            if tag.get("is_owner"):
                owners.append(name)
            if tag.get("is_person"):
                people.append(name)
            if tag.get("is_owner") or tag.get("is_person"):
                fields.setdefault("author", name)
        fields.update(tags=names, owners=owners, people=people)

    facts = data.get("fc_facts")
    if isinstance(facts, list) and facts and isinstance(facts[0], dict):
        thumbs = facts[0].get("fc_thumbs")
        offset = thumbs[0] if isinstance(thumbs, list) and thumbs else 0
        fields["thumbnail"] = f"https://thumbs.externulls.com/videos/{key}/{offset}.webp"
        if facts[0].get("fc_created"):
            fields["publish_date"] = facts[0]["fc_created"]
    return fields
