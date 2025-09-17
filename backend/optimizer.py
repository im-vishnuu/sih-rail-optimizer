import json
import pandas as pd
from pathlib import Path

# ------------------ Utilities ------------------ #
def _parse_time_to_min(hhmm: str) -> int:
    hh, mm = map(int, str(hhmm).strip().split(":"))
    return hh * 60 + mm

def _fmt(mins: float | int) -> str:
    m = int(round(mins))
    return f"{(m // 60) % 24:02d}:{m % 60:02d}"

def _parse_stops(stops_str: str) -> dict:
    """
    'SC|dep=06:26;MJF|arr=06:36,dep=06:40' -> 
    {'SC': {'dep': 386}, 'MJF': {'arr': 396, 'dep': 400}}
    """
    out = {}
    for token in str(stops_str).split(";"):
        token = token.strip()
        if not token or "|" not in token:
            continue
        st, rest = token.split("|", 1)
        times = {}
        for part in rest.split(","):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                times[k.strip()] = _parse_time_to_min(v.strip())
        if times:
            out[st] = times
    return out

# ------------------ Core Optimizer ------------------ #
def optimize(trains_csv: str = "trains.csv", network_json: str = "tracks.json") -> dict:
    """
    Reads your trains.csv + tracks.json and returns a dict:
    {
      "T1201": [
        {"station":"SC","arrival":null,"departure":"08:34","action":"Depart"},
        {"station":"MJF","arrival":"08:40","departure":"08:42","action":"Proceed"},
        ...
      ],
      ...
    }
    """
    # Load inputs from current folder
    base = Path(__file__).parent
    trains_path = base / trains_csv
    network_path = base / network_json

    df = pd.read_csv(trains_path)
    network = json.loads(network_path.read_text(encoding="utf-8"))

    # Track rules
    rules = network["rules"]
    headway_min = rules["minHeadwaySec"] / 60.0  # 180s -> 3 min

    # Build edge map for quick distance lookup
    edge_map = {(e["u"], e["v"]): e for e in network["edges"]}

    # Priority ordering
    prio_map = {"High": 1, "Medium": 2, "Low": 3}
    df["PrioRank"] = df["Priority"].map(prio_map).fillna(2)

    # Precompute each train's start departure minute (from Stops)
    start_dep_list, parsed_stops = [], []
    for _, row in df.iterrows():
        stops = _parse_stops(row["Stops"])
        parsed_stops.append(stops)
        route = [s.strip() for s in str(row["Route"]).split(",")]
        start_station = route[0]
        # Prefer explicit dep at start station; else first dep we can find; else default 06:00
        dep_min = stops.get(start_station, {}).get("dep", None)
        if dep_min is None:
            for st, td in stops.items():
                if "dep" in td:
                    dep_min = td["dep"]
                    break
        start_dep_list.append(dep_min if dep_min is not None else 6 * 60)
    df["StartDepMin"] = start_dep_list

    # Sort trains by (priority, start time)
    df_sorted = df.sort_values(["PrioRank", "StartDepMin"]).reset_index(drop=True)

    schedules: dict[str, list[dict]] = {}
    # Resource timeline: last end time per directed edge (u, v)
    edge_last: dict[tuple[str, str], dict] = {}

    for _, row in df_sorted.iterrows():
        tid = str(row["TrainID"])
        route = [s.strip() for s in str(row["Route"]).split(",")]
        speed_kmph = float(row["MaxSpeed_kmph"]) if float(row["MaxSpeed_kmph"]) > 0 else 60.0

        curr_dep = int(row["StartDepMin"])  # when we enter the first block
        schedules[tid] = []

        # Starting station record (use actual dep time from CSV)
        schedules[tid].append({
            "station": route[0],
            "arrival": None,
            "departure": _fmt(curr_dep),
            "action": "Depart"
        })

        for i in range(len(route) - 1):
            u, v = route[i], route[i + 1]
            edge = edge_map.get((u, v))
            if not edge:
                # If a route segment isn't in tracks.json, skip it gracefully
                continue

            # Base travel time from distance & train speed
            travel_min = edge["distance_km"] * 60.0 / speed_kmph

            # Proposed block entry = current departure
            start = float(curr_dep)
            wait = 0.0
            last = edge_last.get((u, v))
            if last:
                # Headway: can't enter until last train on edge has cleared + headway
                min_start = last["end"] + headway_min
                if start < min_start:
                    wait = min_start - start
                    start = min_start

            end = start + travel_min

            # Update action at station u
            if wait > 0:
                schedules[tid][-1]["action"] = f"Hold {int(round(wait))} min (headway) behind {last['train']}"
            else:
                if schedules[tid][-1]["action"] != "Depart":
                    schedules[tid][-1]["action"] = "Proceed"

            # Reserve edge
            edge_last[(u, v)] = {"end": end, "train": tid}

            # Arrival at v
            arrive = end
            is_final = (i == len(route) - 2)

            if is_final:
                schedules[tid].append({
                    "station": v,
                    "arrival": _fmt(arrive),
                    "departure": None,
                    "action": "Arrive (final)"
                })
            else:
                dwell = rules["defaultDwellSec"]["small"] / 60.0  # 2 min
                dep_v = arrive + dwell
                schedules[tid].append({
                    "station": v,
                    "arrival": _fmt(arrive),
                    "departure": _fmt(dep_v),
                    "action": "Proceed"
                })
                curr_dep = dep_v  # next edge entry

    return schedules


# ------------------ Script Entry ------------------ #
if __name__ == "__main__":
    result = optimize("trains.csv", "tracks.json")
    # Pretty-print JSON to console and also write a file for frontend
    print(json.dumps(result, indent=2))
    Path("schedule.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("\nSaved schedule.json alongside optimizer.py")
