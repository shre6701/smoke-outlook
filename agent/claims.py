"""Stage 6: claim checker (SPEC §2 item 5). Rules only, no language model.

Claims come from a hand-curated list (agent/claims.csv: who said it, when, URL, exact words).
Each is rated against the smoke source ledger "consistent / not consistent / can't tell", with
the reasoning written out, and is published only after a person approves it.

- Share of ALL pollution (e.g. "stubble burning is 33% of Delhi's PM2.5"): can't tell. Our
  simulated fire smoke is not validated in absolute amounts (Stage 3), so we cannot say what
  share of all pollution it is.
- Share of FIRE smoke from a country: compared with the hindcast ledger (point-in-time runs of
  2024 and 2025, one per day, first 24 h), widened by how much ledger shares typically moved
  between forecasts. Outside the hindcast seasons: can't tell.

    uv run python -m agent.claims                 # rate all claims (drafts)
    uv run python -m agent.claims --approve ID    # publish one rating after reading it
"""

import argparse
import csv
from datetime import date, datetime
from pathlib import Path

from ingest import db

CLAIMS = Path(__file__).with_name("claims.csv")
NAMES = {"IN": "India", "PK": "Pakistan", "NP": "Nepal", "BD": "Bangladesh"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS claim_rating (
    id          text PRIMARY KEY,
    rating      text NOT NULL CHECK (rating IN ('consistent', 'not consistent', 'can''t tell')),
    reasoning   text NOT NULL,
    model_min   real,
    model_max   real,
    model_mean  real,
    days        integer,
    rated_at    timestamptz NOT NULL DEFAULT now(),
    approved_at timestamptz          -- NULL = draft, not shown in the app
);
"""


def load() -> list[dict]:
    return list(csv.DictReader(CLAIMS.open(newline="", encoding="utf-8")))


def daily_shares(conn, city: str, country: str, d0: date, d1: date) -> list[float]:
    """Share of the city's simulated fire smoke from `country`, one value per hindcast day."""
    rows = conn.execute(
        """
        SELECT (r.run_at AT TIME ZONE 'UTC')::date AS day,
               sum(s.pm25_ugm3) FILTER (WHERE s.country = %(c)s) / nullif(sum(s.pm25_ugm3), 0)
        FROM hindcast_source s JOIN hindcast_run r USING (run_id)
        WHERE s.receptor = %(city)s
          AND (r.run_at AT TIME ZONE 'UTC')::date BETWEEN %(d0)s AND %(d1)s
          AND s.valid_at >= r.run_at AND s.valid_at < r.run_at + interval '24 hours'
        GROUP BY 1 ORDER BY 1
        """,
        {"c": country, "city": city, "d0": d0, "d1": d1},
    ).fetchall()
    return [float(v or 0.0) for _, v in rows]


def revision(conn, city: str) -> float:
    """Typical change of a ledger share between forecasts (fraction), from the hindcasts."""
    from api import main as api

    pts = (api.skill(conn).get(city) or {}).get("ledger_points")
    return ((pts or {}).get("median") or 10.0) / 100  # median change, percentage points


def rate(claim: dict, shares: list[float], rev: float) -> dict:
    city, src = claim["city"], claim["source"]
    lo, hi = float(claim["claimed_min"]), float(claim["claimed_max"])
    if claim["metric"] == "share_of_total":
        return {"rating": "can't tell", "reasoning": (
            f"The claim is about the share of ALL pollution in {city}. Our model simulates fire "
            "smoke only, and its amounts are not validated against stations (they look too low), "
            "so it cannot say what share of all pollution fire smoke is. Benchmark: IITM's "
            "decision support system, which uses a different method.")}  # fmt: skip
    name = NAMES.get(src, src)
    if not shares:
        return {"rating": "can't tell", "reasoning": (
            f"No point-in-time hindcast covers {claim['window_from']} to {claim['window_to']} "
            f"for {city}, so there is nothing to compare with.")}  # fmt: skip
    mn, mx, mean = min(shares), max(shares), sum(shares) / len(shares)
    what = (
        f"In our hindcasts ({len(shares)} days), fires in {name} gave {mn:.0%} to {mx:.0%} "
        f"(mean {mean:.0%}) of the simulated fire smoke reaching {city}. Such shares "
        f"typically moved by about {rev * 100:.0f} percentage points between forecasts. The "
        f"claim, as we read it, is {lo:.0%} to {hi:.0%}."
    )
    common = {"model_min": mn, "model_max": mx, "model_mean": mean, "days": len(shares)}
    if mx + rev < lo or mn - rev > hi:
        return {"rating": "not consistent", "reasoning": what + " The two do not overlap even "
                "allowing for that change.", **common}  # fmt: skip
    if lo <= mx and mn <= hi:
        return {"rating": "consistent", "reasoning": what + " They overlap. This checks the "
                "direction and rough size only; the model's day-to-day timing is not reliable "
                "here.", **common}  # fmt: skip
    return {"rating": "can't tell", "reasoning": what + " They overlap only within the usual "
            "forecast change, which is too close to call.", **common}  # fmt: skip


def rate_all(conn) -> list[dict]:
    conn.execute(SCHEMA)
    out = []
    for c in load():
        d0, d1 = date.fromisoformat(c["window_from"]), date.fromisoformat(c["window_to"])
        shares = (daily_shares(conn, c["city"], c["source"], d0, d1)
                  if c["metric"] == "share_of_fire_smoke" else [])  # fmt: skip
        r = rate(c, shares, revision(conn, c["city"]))
        conn.execute(
            """
            INSERT INTO claim_rating (id, rating, reasoning, model_min, model_max, model_mean, days)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET rating = EXCLUDED.rating,
                reasoning = EXCLUDED.reasoning, model_min = EXCLUDED.model_min,
                model_max = EXCLUDED.model_max, model_mean = EXCLUDED.model_mean,
                days = EXCLUDED.days, rated_at = now(),
                approved_at = CASE WHEN claim_rating.rating = EXCLUDED.rating
                                    AND claim_rating.reasoning = EXCLUDED.reasoning
                                   THEN claim_rating.approved_at END
            """,
            (c["id"], r["rating"], r["reasoning"], r.get("model_min"), r.get("model_max"),
             r.get("model_mean"), r.get("days")),
        )  # fmt: skip
        out.append({**c, **r})
    conn.commit()
    return out


def approve(conn, claim_id: str) -> bool:
    n = conn.execute("UPDATE claim_rating SET approved_at = now() WHERE id = %s",
                     (claim_id,)).rowcount  # fmt: skip
    conn.commit()
    return bool(n)


def published(conn) -> list[dict]:
    """Approved ratings joined with the curated claim text (for the app)."""
    conn.execute(SCHEMA)
    rated = {r[0]: r for r in conn.execute(
        "SELECT id, rating, reasoning, approved_at FROM claim_rating "
        "WHERE approved_at IS NOT NULL").fetchall()}  # fmt: skip
    return [{"id": c["id"], "said_by": c["said_by"], "said_on": c["said_on"], "url": c["url"],
             "quote": c["quote"], "city": c["city"], "rating": rated[c["id"]][1],
             "reasoning": rated[c["id"]][2], "approved_at": rated[c["id"]][3].isoformat()}
            for c in load() if c["id"] in rated]  # fmt: skip


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    ap.add_argument("--approve", metavar="ID")
    args = ap.parse_args()
    with db.connect() as conn:
        if args.approve:
            print("approved" if approve(conn, args.approve) else "no such rated claim")
            return
        for r in rate_all(conn):
            print(f"{r['id']}: {r['rating'].upper()} — {r['reasoning'][:160]}")
        print(f"\nDrafts until approved ({datetime.now():%Y-%m-%d}). Read each, then "
              "--approve ID.")  # fmt: skip


if __name__ == "__main__":
    main()
