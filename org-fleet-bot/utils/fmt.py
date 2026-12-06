"""Small formatting helpers shared by cogs."""


def stats_line(r) -> str:
    parts = []
    if r["role"]:
        parts.append(r["role"])
    if r["size"]:
        parts.append(r["size"])
    if r["crew_min"] != r["crew_max"]:
        parts.append(f"Crew {r['crew_min']}–{r['crew_max']}")
    else:
        parts.append(f"Crew {r['crew_max']}")
    if r["cargo_scu"]:
        parts.append(f"{r['cargo_scu']} SCU")
    if r["scm_speed"]:
        parts.append(f"SCM {r['scm_speed']} m/s")
    return " · ".join(parts)


def ship_label(nickname, type_name) -> str:
    return f'"{nickname}" ({type_name})' if nickname else type_name
