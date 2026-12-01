"""Display filters for the saved full-fight and Tian Chengsi sword rows."""


def sword_number(row):
    number = row.get("swordNumber")
    if number in (1, 2):
        return number
    name = row.get("name") or ""
    if name.startswith("*"):
        for number in (1, 2):
            if name.endswith(f"（剑{number}）"):
                return number
    return 0


def sword_numbers(rows):
    return {number for row in rows if (number := sword_number(row))}


def healer_name(row):
    name = row.get("name") or ""
    if number := sword_number(row):
        return row.get("sourceName") or name.removeprefix("*").removesuffix(f"（剑{number}）")
    return name


def healing_players(metric):
    return {**metric.get("player", {}), **metric.get("displayPlayers", {})}
