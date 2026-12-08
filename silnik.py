#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Challengerometr - silnik strony.

Uruchamiany co kilkanascie minut przez GitHub Actions. Czyta trzy publiczne
strony op.gg (profil, ranking, postacie), dopisuje zmiany do historii i zapisuje
wszystko w jednym pliku dane/dane.json, ktory czyta strona index.html.
Tylko biblioteka standardowa Pythona.
"""
import gzip
import json
import os
import random
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import quote

VERSION = "www-1.0"
CONFIG = {
    "game_name": "Ctairan",
    "tag": "EUW",
    "region": "euw",
    "season_end_utc": "2027-01-05T23:45:00Z",
    "poll_minutes": 10,
    "champions_minutes": 55,
}
DATA_DIR = os.environ.get("CHM_DATA", "dane")
DANE_PATH = os.path.join(DATA_DIR, "dane.json")

# Dzienne punkty LP z wykresu "Tier graph" na op.gg (stan na 7.12.2026),
# zeby wykres historii nie startowal od zera. Dotyczy tylko Ctairan#EUW.
SEED_DAILY = [
    ("2026-11-27", 676), ("2026-11-28", 655), ("2026-11-29", 565),
    ("2026-11-30", 751), ("2026-12-01", 582), ("2026-12-02", 598),
    ("2026-12-03", 772), ("2026-12-04", 847), ("2026-12-05", 1033),
    ("2026-12-06", 987), ("2026-12-07", 931),
]

# Ostatnie 20 rankedow z listy gier na op.gg (od najstarszej do najnowszej),
# stan przy bilansie 684W 643L (7.12.2026, 23:43). Od tego miejsca silnik
# dopisuje wyniki sam, patrzac na zmiany bilansu.
SEED_RESULTS = {"game_name": "ctairan", "tag": "euw", "w": 684, "l": 643, "lp": 975,
                "seq": "WWLLLLWWLLLWWLLWWWWL",
                # zmiana LP w kazdej z tych gier (dwie wygrane bez podanego LP przyjete jako +26)
                "deltas": [54, 27, -34, 0, -34, -34, 52, 26, -34, -34, -34, 52, 26, -34, -34, 26, 26, 26, 26, -34]}

# Stan o polnocy 7.12.2026 (czas polski), odtworzony z listy gier na op.gg:
# od polnocy do 23:43 zagral 20 gier (10W 10L, +35 LP), wiec dzien zaczal z 940 LP.
SEED_DAY_ANCHOR = {"t": "2026-12-06T22:59:59Z", "lp": 940, "w": 674, "l": 633, "anchor": True}

UA = ("Mozilla/5.0 (X11; Linux x86_64) Challengerometr/" + VERSION
      + " (strona kibica jednego profilu)")

TIERS = ["Challenger", "Grandmaster", "Master", "Diamond", "Emerald",
         "Platinum", "Gold", "Silver", "Bronze", "Iron"]
TIER_RE = "(" + "|".join(TIERS) + ")"
NUM_RE = re.compile(r"^[\d,]+$")



def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg):
    print("[" + now_iso() + "] " + msg, flush=True)


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def to_int(s):
    d = re.sub(r"[^\d]", "", s or "")
    return int(d) if d else None


def to_float(s):
    m = re.search(r"-?\d+(?:\.\d+)?", (s or "").replace(",", ""))
    return float(m.group(0)) if m else None


def parse_ago(text):
    """'11 minutes ago' -> liczba minut."""
    if not text:
        return None
    t = text.lower()
    if "just now" in t or "second" in t:
        return 0
    m = re.search(r"(\d+|an?)\s+(minute|hour|day|week|month|year)", t)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
    mult = {"minute": 1, "hour": 60, "day": 1440, "week": 10080,
            "month": 43200, "year": 525600}[m.group(2)]
    return n * mult


# ------------------------------------------------------------ pobieranie HTML

def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace")


class TextTokens(HTMLParser):
    """Zamienia HTML na liste widocznych kawalkow tekstu (w kolejnosci)."""
    SKIP = {"script", "style", "noscript", "svg", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.toks = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip > 0:
            self.skip -= 1

    def handle_data(self, data):
        if self.skip:
            return
        t = re.sub(r"\s+", " ", data).strip()
        if t:
            self.toks.append(t)


def tokens(html):
    p = TextTokens()
    p.feed(html)
    p.close()
    return p.toks


# ------------------------------------------------------------------- parsery

def parse_profile(T, name):
    """Strona profilu: ranga, LP, bilans, miejsce w rankingu, 7 dni, mastery."""
    S = " ".join(T)
    out = {}

    m = re.search(r"Ladder Rank\s+([\d,]+)\s*\(\s*([\d.]+)\s*% of top\s*\)", S)
    if m:
        out["ladder_rank"] = to_int(m.group(1))
        out["top_pct"] = float(m.group(2))

    m = re.search(r"Last updated\s*:?\s*(.{1,40}?)\s+(?:Summary|Style|Champions)\b", S)
    if m:
        out["opgg_updated_text"] = m.group(1).strip()
        out["opgg_updated_min"] = parse_ago(m.group(1))

    m = re.search(r"Ranked Solo/Duo\s+" + TIER_RE + r"(?:\s+(\d))?\s+([\d,]+)\s*LP\s+"
                  r"([\d,]+)\s*W\s+([\d,]+)\s*L\s+Win rate\s+(\d+)\s*%", S)
    if m:
        out["tier"] = m.group(1)
        out["division"] = to_int(m.group(2)) if m.group(2) else None
        out["lp"] = to_int(m.group(3))
        out["wins"] = to_int(m.group(4))
        out["losses"] = to_int(m.group(5))

    m = re.search(r"%\s+" + TIER_RE + r"(?:\s+(\d))?\s+([\d,]+)\s*LP\s+Top tier", S)
    if m:
        out["peak"] = {"tier": m.group(1), "lp": to_int(m.group(3))}

    low = name.lower()
    for i, t in enumerate(T[:-1]):
        if t.lower() == low and T[i + 1].startswith("#"):
            if i > 0 and T[i - 1].isdigit():
                out["level"] = int(T[i - 1])
            break

    # poprzednie sezony:  Season | Tier | LP | S2024 S2 | Emerald 4 | 12 | ...
    seasons = []
    for i in range(len(T) - 3):
        if T[i] == "Season" and T[i + 1] == "Tier" and T[i + 2] == "LP":
            j = i + 3
            while j + 2 < len(T) and re.match(r"^S\d{4}", T[j]):
                seasons.append({"season": T[j], "tier": T[j + 1], "lp": to_int(T[j + 2])})
                j += 3
            break
    if seasons:
        out["seasons"] = seasons

    # ranked win rate z ostatnich 7 dni:  Yunara | 20 | W | 15 | L | 57%
    idx = [i for i, t in enumerate(T) if t.startswith("Ranked win rate in past 7 days")]
    after_week = None
    if idx:
        i = idx[-1] + 1
        while i < len(T) and T[i] in ("Champion", "Win rate"):
            i += 1
        week = []
        while i < len(T) - 2:
            nm = T[i]
            if re.match(r"^[\d,.%]+$", nm) or nm in ("ADVERTISEMENT", "Mastery", "Remove ads", "Show more"):
                break
            j = i + 1
            w = l = 0
            if j + 1 < len(T) and T[j].isdigit() and T[j + 1] == "W":
                w = int(T[j]); j += 2
            if j + 1 < len(T) and T[j].isdigit() and T[j + 1] == "L":
                l = int(T[j]); j += 2
            if not (j < len(T) and re.match(r"^\d+%$", T[j])) or (w + l) == 0:
                break
            week.append({"name": nm, "w": w, "l": l})
            i = j + 1
        out["week"] = week
        after_week = i

    # mastery:  32 | Kayle | 359,248 pts
    if after_week is not None:
        mastery = []
        for i in range(after_week, min(len(T) - 2, after_week + 60)):
            if T[i].isdigit() and T[i + 2].endswith(" pts"):
                mastery.append({"level": int(T[i]), "name": T[i + 1], "points": to_int(T[i + 2])})
        if mastery:
            out["mastery"] = mastery

    out["ok"] = "lp" in out
    return out


def _ladder_row(T, i):
    """Wiersz rankingu od indeksu i:  4533 | Ctairan | # | EUW | Master | M | 983 | 169 | 683 | W | 642 | L | 52%"""
    row = {"rank": to_int(T[i]), "name": T[i + 1], "tag": T[i + 3],
           "tier": None, "lp": None, "level": None, "wins": None, "losses": None}
    seg = T[i + 4:i + 18]
    nums = []
    for k, t in enumerate(seg):
        if k >= 3 and NUM_RE.match(t) and k + 2 < len(seg) and seg[k + 2] == "#":
            break  # poczatek nastepnego wiersza
        if t in TIERS and row["tier"] is None:
            row["tier"] = t
            continue
        if NUM_RE.match(t):
            nxt = seg[k + 1] if k + 1 < len(seg) else ""
            if nxt == "W":
                row["wins"] = to_int(t)
            elif nxt == "L":
                row["losses"] = to_int(t)
            else:
                nums.append(to_int(t))
        if re.match(r"^\d+%$", t):
            break
    if nums:
        row["lp"] = nums[0]
    if len(nums) > 1:
        row["level"] = nums[1]
    return row


def parse_ladder(T, name, tag):
    """Strona rankingu: progi Challenger/GM z naglowka i wiersze graczy."""
    S = " ".join(T)
    out = {"cutoffs": None, "rows": [], "row": None}
    cuts = re.findall(r"([\d,]+)\s*LP\s+(?:\d+\s+)?([\d,]+)\s+Summoners", S)
    if len(cuts) >= 2:
        out["cutoffs"] = {"challenger": to_int(cuts[0][0]), "grandmaster": to_int(cuts[1][0]),
                          "challenger_slots": to_int(cuts[0][1]), "grandmaster_slots": to_int(cuts[1][1])}
    try:
        start = T.index("Win rate", T.index("Most champions"))
    except ValueError:
        start = 0
    low_n, low_t = name.lower(), tag.lower()
    i = start
    while i < len(T) - 6:
        if NUM_RE.match(T[i]) and T[i + 2] == "#":
            row = _ladder_row(T, i)
            if row["lp"] is not None and row["tier"]:
                out["rows"].append({"rank": row["rank"], "lp": row["lp"]})
                if row["name"].lower() == low_n and row["tag"].lower() == low_t:
                    out["row"] = row
                i += 6
                continue
        i += 1
    return out


def parse_champions(T):
    """Tabela postaci z biezacego sezonu (strona /champions)."""
    try:
        h = T.index("Penta kill")
    except ValueError:
        return None
    rows = []
    i = h + 1
    n = len(T)
    while i < n - 6:
        a = T[i]
        nm = T[i + 1]
        if ((a == "-" or a.isdigit()) and T[i - 1] != "vs"
                and not re.match(r"^[\d,.\-]+$", nm) and nm not in ("W", "L", "vs")):
            j = i + 2
            w = l = None
            if j + 1 < n and T[j].isdigit() and T[j + 1] == "W":
                w = int(T[j]); j += 2
            if j + 1 < n and T[j].isdigit() and T[j + 1] == "L":
                l = int(T[j]); j += 2
            if (w is not None or l is not None) and j < n and re.match(r"^\d+%$", T[j]):
                seg = T[j + 1:j + 20]
                row = {"rank": (None if a == "-" else int(a)), "name": nm,
                       "w": w or 0, "l": l or 0}
                for t in seg:
                    if re.match(r"^[\d.]+:1$", t):
                        row["kda"] = to_float(t)
                        break
                for t in seg:
                    m = re.match(r"^([\d.]+) / ([\d.]+) / ([\d.]+)(?: \((\d+)%\))?", t)
                    if m:
                        row["k"], row["d"], row["a"] = float(m.group(1)), float(m.group(2)), float(m.group(3))
                        if m.group(4):
                            row["kp"] = int(m.group(4))
                        break
                pm = [k for k, t in enumerate(seg) if t.endswith("/m")]
                if len(pm) >= 3:
                    row["dmg_min"] = to_float(seg[pm[0]])
                    row["cs_min"] = to_float(seg[pm[1]])
                    row["cs"] = to_float(seg[pm[1] - 1])
                    row["gold_min"] = to_float(seg[pm[2]])
                    row["gold"] = to_int(seg[pm[2] - 1])
                    mk = seg[pm[2] + 1:pm[2] + 5]
                    mk = [(to_int(x) or 0) if x != "-" else 0 for x in mk] + [0, 0, 0, 0]
                    row["double"], row["triple"], row["quadra"], row["penta"] = mk[:4]
                rows.append(row)
                i = j + 1
                continue
        i += 1
    if not rows:
        return None
    total = None
    if rows[0]["name"].lower().startswith("all champ"):
        total = rows.pop(0)
    return {"total": total, "rows": rows}


# -------------------------------------------------------------------- silnik

class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        d = load_json(DANE_PATH, {})
        self.state = d.get("state") or {}
        self.history = d.get("history")
        mine = cfg["game_name"].lower() == "ctairan" and cfg["tag"].lower() == "euw"
        if self.history is None:
            self.history = []
            if mine:
                for day, lp in SEED_DAILY:
                    self.history.append({"t": day + "T12:00:00Z", "lp": lp, "seed": True})
                self.history.append(dict(SEED_DAY_ANCHOR))
        self.state.setdefault("engine", {})
        self.state["engine"].update({"version": VERSION, "poll_minutes": cfg["poll_minutes"]})

    # adresy
    def slug(self):
        return quote(self.cfg["game_name"]) + "-" + quote(self.cfg["tag"])

    def url_profile(self):
        return "https://op.gg/lol/summoners/%s/%s" % (self.cfg["region"], self.slug())

    def url_champions(self):
        return self.url_profile() + "/champions"

    def url_ladder(self, page):
        return "https://op.gg/lol/leaderboards/tier?region=%s&page=%d" % (self.cfg["region"], page)

    def find_on_ladder(self, rank_hint, lp_hint):
        """Szuka wiersza gracza w rankingu. Zwraca (wiersz albo None, progi albo None)."""
        name, tag = self.cfg["game_name"], self.cfg["tag"]
        page = ((rank_hint - 1) // 100 + 1) if rank_hint else 1
        tried = set()
        cuts = None
        for _ in range(5):
            if page < 1 or page in tried:
                break
            tried.add(page)
            T = tokens(fetch(self.url_ladder(page)))
            info = parse_ladder(T, name, tag)
            if info["cutoffs"]:
                cuts = info["cutoffs"]
            if info["row"]:
                return info["row"], cuts
            rows = info["rows"]
            if not rows or lp_hint is None or not rank_hint:
                break
            if lp_hint > rows[0]["lp"]:
                page -= 1
            elif lp_hint < rows[-1]["lp"]:
                page += 1
            else:
                page = page + 1 if (page + 1) not in tried else page - 1
            time.sleep(1.5 + random.random())
        return None, cuts

    def _update_games(self, last, point):
        """Lista ostatnich gier (wynik + zmiana LP) budowana ze zmian bilansu.
        '?' oznacza gry rozegrane, gdy aplikacja nie patrzyla (kolejnosc nieznana)."""
        if point["w"] is None or point["l"] is None:
            return
        st = self.state
        sd = SEED_RESULTS
        mine = self.cfg["game_name"].lower() == sd["game_name"] and self.cfg["tag"].lower() == sd["tag"]
        games = st.get("games")
        ref = last
        if games is None:
            old = (st.get("results") or {}).get("seq", "")
            if mine and (old.startswith(sd["seq"]) or (not old and last is None)):
                games = [{"r": r, "lp": d} for r, d in zip(sd["seq"], sd["deltas"])]
                games += [{"r": c, "lp": None} for c in old[len(sd["seq"]):]]
                if last is None:
                    ref = {"w": sd["w"], "l": sd["l"], "lp": sd["lp"]}
            else:
                games = [{"r": c, "lp": None} for c in old]
        if ref is not None and ref.get("w") is not None and ref.get("l") is not None:
            dW, dL = point["w"] - ref["w"], point["l"] - ref["l"]
            k = dW + dL
            each = round((point["lp"] - ref["lp"]) / k, 1) if (k > 0 and ref.get("lp") is not None) else None
            if dW < 0 or dL < 0:
                games = []
            elif k > 0 and dL == 0:
                games += [{"r": "W", "lp": each, "t": point["t"]} for _ in range(k)]
            elif k > 0 and dW == 0:
                games += [{"r": "L", "lp": each, "t": point["t"]} for _ in range(k)]
            elif k > 0:
                games += [{"r": "?", "lp": each, "bw": dW, "bl": dL, "bk": k, "t": point["t"]} for _ in range(k)]
        st["games"] = games[-80:]

    def poll(self):
        cfg = self.cfg
        t = now_iso()
        prof = parse_profile(tokens(fetch(self.url_profile())), cfg["game_name"])
        if not prof.get("ok"):
            raise RuntimeError("nie udalo sie odczytac profilu (op.gg zmienil strone albo blokuje)")
        time.sleep(1.0 + random.random())
        row, cuts = self.find_on_ladder(prof.get("ladder_rank"), prof.get("lp"))

        cur = {"t": t, "tier": prof.get("tier"), "division": prof.get("division"),
               "lp": prof["lp"], "wins": prof.get("wins"), "losses": prof.get("losses"),
               "ladder_rank": prof.get("ladder_rank"), "top_pct": prof.get("top_pct"),
               "source": "profil",
               "opgg_updated_text": prof.get("opgg_updated_text"),
               "opgg_updated_min": prof.get("opgg_updated_min"),
               "profile_lp": prof["lp"], "ladder_lp": row["lp"] if row else None}
        if row and row.get("wins") is not None and row.get("losses") is not None:
            games_p = (prof.get("wins") or 0) + (prof.get("losses") or 0)
            games_l = row["wins"] + row["losses"]
            if games_l >= games_p:
                cur.update({"tier": row["tier"] or cur["tier"], "lp": row["lp"], "wins": row["wins"],
                            "losses": row["losses"], "ladder_rank": row["rank"], "source": "ranking"})

        st = self.state
        st["player"] = {"game_name": cfg["game_name"], "tag": cfg["tag"], "region": cfg["region"],
                        "level": prof.get("level"), "profile_url": self.url_profile()}
        st["now"] = cur
        for key in ("peak", "week", "mastery", "seasons"):
            if prof.get(key):
                st[key] = prof[key]
        if st.get("peak") and cur["lp"] > st["peak"]["lp"] and cur["tier"] in TIERS[:3]:
            st["peak"] = {"tier": cur["tier"], "lp": cur["lp"]}
        if cuts:
            st["cutoffs"] = {"t": t, "challenger": cuts["challenger"], "grandmaster": cuts["grandmaster"]}
        last = None
        for p in reversed(self.history):
            if not p.get("seed") and not p.get("anchor"):
                last = p
                break
        point = {"t": t, "lp": cur["lp"], "w": cur["wins"], "l": cur["losses"],
                 "rank": cur["ladder_rank"],
                 "chall": st.get("cutoffs", {}).get("challenger"),
                 "gm": st.get("cutoffs", {}).get("grandmaster")}
        changed = (last is None or any(last.get(k) != point[k] for k in ("lp", "w", "l", "chall", "gm")))
        self._update_games(last, point)
        if changed:
            self.history.append(point)
            if last is not None and (last.get("lp") != point["lp"] or last.get("w") != point["w"]
                                     or last.get("l") != point["l"]):
                log("ZMIANA: %s LP (%+d), bilans %sW %sL" % (
                    point["lp"], point["lp"] - (last.get("lp") or point["lp"]), point["w"], point["l"]))

        age = 1e9
        try:
            age = time.time() - datetime.strptime(st["champions"]["t"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc).timestamp()
        except Exception:
            pass
        if age > cfg["champions_minutes"] * 60:
            time.sleep(1.0 + random.random())
            try:
                ch = parse_champions(tokens(fetch(self.url_champions())))
                if ch:
                    ch["t"] = now_iso()
                    st["champions"] = ch
                else:
                    log("uwaga: nie odczytalem tabeli postaci")
            except Exception as e:  # postacie sa dodatkiem, nie przerywamy
                log("uwaga: postacie niedostepne (%s)" % e)

        eng = st["engine"]
        eng["last_check"] = now_iso()
        eng["last_ok"] = eng["last_check"]
        eng["last_error"] = None
        eng["checks"] = eng.get("checks", 0) + 1
        log("OK: %s %s LP, %sW %sL, miejsce %s, progi Chall %s / GM %s, zrodlo: %s, op.gg odswiezony: %s" % (
            cur["tier"], cur["lp"], cur["wins"], cur["losses"], cur["ladder_rank"],
            st.get("cutoffs", {}).get("challenger"), st.get("cutoffs", {}).get("grandmaster"),
            cur["source"], cur.get("opgg_updated_text")))

    def save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        save_json(DANE_PATH, {"state": self.state, "history": self.history,
                              "config": {"season_end_utc": self.cfg["season_end_utc"],
                                         "poll_minutes": self.cfg["poll_minutes"],
                                         "mode": "www", "version": VERSION},
                              "server_time": now_iso()})


def main():
    eng = Engine(CONFIG)
    try:
        eng.poll()
    except Exception as e:
        msg = "%s: %s" % (type(e).__name__, e)
        log("BLAD: " + msg)
        eng.state["engine"]["last_check"] = now_iso()
        eng.state["engine"]["last_error"] = msg
    eng.save()


if __name__ == "__main__":
    main()
