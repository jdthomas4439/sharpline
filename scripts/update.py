"""
Sharpline data updater. Runs on GitHub Actions (free) every hour and writes data/bundle.js,
which the app loads. Everything here is keyless except the optional Odds API pull.

Sources
  NFL results + real closing lines ...... nflverse (GitHub)
  NBA / NHL / MLB results ............... sportsdataverse (GitHub)
  College football results + lines ...... CollegeFootballData via sportsdataverse (GitHub)
  NBA / NHL / MLB / college hoops lines . ESPN scoreboard, saved before each game (builds your own archive)
  College basketball results ............ ESPN scoreboard
  Injuries .............................. ESPN injuries feed
  Weather ............................... Open-Meteo forecast (outdoor football)
  Live sportsbook odds (optional) ....... The Odds API, only if the ODDS_API_KEY secret is set
  Kalshi + Polymarket prices ............ their public market-data APIs (no account needed)
  Line history for move alerts .......... hourly snapshots of all of the above
"""
import re
import os, json, math, time, io, datetime as dt, traceback
from zoneinfo import ZoneInfo
import requests
import pandas as pd

ET = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
SDV = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
NFLVERSE = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
ESPN = "https://site.api.espn.com/apis/site/v2/sports"
UA = {"User-Agent": "Mozilla/5.0 (Sharpline personal research)"}
NOW = dt.datetime.now(dt.timezone.utc)
TODAY_ET = NOW.astimezone(ET).date()
LOG = []

def log(msg):
    print(msg, flush=True); LOG.append(msg)

def get(url, params=None, tries=3, timeout=40):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=timeout)
            if r.status_code == 200: return r
            log(f"  {r.status_code} from {url}")
            if r.status_code in (400, 401, 403, 404, 422): return None
        except Exception as e:
            log(f"  error {e} on {url}")
        time.sleep(2 * (i + 1))
    return None

def get_json(url, params=None):
    r = get(url, params)
    try: return r.json() if r is not None else None
    except Exception: return None

def parquet(url):
    r = get(url, timeout=90)
    if r is None: return None
    try: return pd.read_parquet(io.BytesIO(r.content))
    except Exception as e:
        log(f"  could not read parquet {url}: {e}"); return None

def nz(x):
    if x is None: return None
    try:
        if isinstance(x, float) and math.isnan(x): return None
    except Exception: pass
    return x

def et(ts):
    t = pd.Timestamp(ts)
    t = t.tz_localize("UTC") if t.tzinfo is None else t
    t = t.tz_convert(ET); return t.strftime("%Y-%m-%d"), t.strftime("%H:%M")

def load(name, default):
    p = os.path.join(DATA, name)
    try:
        with open(p) as f: return json.load(f)
    except Exception: return default

def save(name, obj):
    with open(os.path.join(DATA, name), "w") as f: json.dump(obj, f, separators=(",", ":"))

def add_rest(games):
    last = {}
    for g in sorted(games, key=lambda x: (x["date"], x["time"])):
        for side, ab in (("ar", g["a"]), ("hr", g["h"])):
            k = (g["season"], ab); d = dt.date.fromisoformat(g["date"])
            g[side] = (d - last[k]).days if k in last else None
            last[k] = d
    return games

def to_rows(games, extra=False):
    out = []
    for g in sorted(games, key=lambda x: (x["date"], x["time"])):
        row = [g["season"], g["date"], g["time"], g["a"], g["h"], g.get("as"), g.get("hs"), g.get("sl"), g.get("tot"),
               g.get("aml"), g.get("hml"), g.get("div", 0), g.get("indoor"), g.get("ar"), g.get("hr"), g.get("neutral", 0),
               g.get("ark"), g.get("hrk")]
        if extra: row += [g.get("dml"), g.get("lg")]
        out.append(row)
    return out

# ---------------------------------------------------------------- team maps
NBA_MAP = {"GS":"GSW","NY":"NYK","NO":"NOP","SA":"SAS","UTAH":"UTA","WSH":"WAS"}
NBA_DIV = {'BOS':'A','BKN':'A','NYK':'A','PHI':'A','TOR':'A','CHI':'C','CLE':'C','DET':'C','IND':'C','MIL':'C','ATL':'SE','CHA':'SE','MIA':'SE','ORL':'SE','WAS':'SE','DEN':'NW','MIN':'NW','OKC':'NW','POR':'NW','UTA':'NW','GSW':'P','LAC':'P','LAL':'P','PHX':'P','SAC':'P','DAL':'SW','HOU':'SW','MEM':'SW','NOP':'SW','SAS':'SW'}
NHL_DIV = {'BOS':'A','BUF':'A','DET':'A','FLA':'A','MTL':'A','OTT':'A','TBL':'A','TOR':'A','CAR':'M','CBJ':'M','NJD':'M','NYI':'M','NYR':'M','PHI':'M','PIT':'M','WSH':'M','CHI':'C','COL':'C','DAL':'C','MIN':'C','NSH':'C','STL':'C','UTA':'C','WPG':'C','ANA':'P','CGY':'P','EDM':'P','LAK':'P','SJS':'P','SEA':'P','VAN':'P','VGK':'P'}
NHL_ESPN = {"LA":"LAK","NJ":"NJD","SJ":"SJS","TB":"TBL","UTAH":"UTA","UTA":"UTA"}
MLB_NAME = {'Arizona Diamondbacks':'ARI','Athletics':'ATH','Oakland Athletics':'ATH','Atlanta Braves':'ATL','Baltimore Orioles':'BAL','Boston Red Sox':'BOS','Chicago Cubs':'CHC','Chicago White Sox':'CWS','Cincinnati Reds':'CIN','Cleveland Guardians':'CLE','Colorado Rockies':'COL','Detroit Tigers':'DET','Houston Astros':'HOU','Kansas City Royals':'KC','Los Angeles Angels':'LAA','Los Angeles Dodgers':'LAD','Miami Marlins':'MIA','Milwaukee Brewers':'MIL','Minnesota Twins':'MIN','New York Mets':'NYM','New York Yankees':'NYY','Philadelphia Phillies':'PHI','Pittsburgh Pirates':'PIT','San Diego Padres':'SD','San Francisco Giants':'SF','Seattle Mariners':'SEA','St. Louis Cardinals':'STL','Tampa Bay Rays':'TB','Texas Rangers':'TEX','Toronto Blue Jays':'TOR','Washington Nationals':'WSH'}
MLB_DIV = {'BAL':'ALE','BOS':'ALE','NYY':'ALE','TB':'ALE','TOR':'ALE','CWS':'ALC','CLE':'ALC','DET':'ALC','KC':'ALC','MIN':'ALC','ATH':'ALW','HOU':'ALW','LAA':'ALW','SEA':'ALW','TEX':'ALW','ATL':'NLE','MIA':'NLE','NYM':'NLE','PHI':'NLE','WSH':'NLE','CHC':'NLC','CIN':'NLC','MIL':'NLC','PIT':'NLC','STL':'NLC','ARI':'NLW','COL':'NLW','LAD':'NLW','SD':'NLW','SF':'NLW'}
MLB_ESPN = {"CHW":"CWS","OAK":"ATH","WSN":"WSH","AZ":"ARI"}
NFL_MAP = {"LA":"LAR","WAS":"WSH"}

def espn_ab(sport, ab):
    if sport == "nba": return NBA_MAP.get(ab, ab)
    if sport == "nhl": return NHL_ESPN.get(ab, ab)
    if sport == "mlb": return MLB_ESPN.get(ab, ab)
    if sport == "nfl": return NFL_MAP.get(ab, ab)
    if sport == "cfb": return CFB_ESPN.get(ab, ab)
    return ab
CFB_ESPN = {"BUFF": "BUF", "AFA": "AF"}                  # ESPN code -> schedule code (their lines were not matching)

def season_year(month_start):
    d = TODAY_ET
    return d.year if d.month >= month_start else d.year - 1

# ---------------------------------------------------------------- NFL (nflverse)
NFL_WX = {}
def build_nfl():
    r = get(NFLVERSE, timeout=90)
    if r is None: return None
    df = pd.read_csv(io.StringIO(r.text))
    first = season_year(3) - 5
    df = df[(df.season >= first) & (df.game_type == "REG")]
    out = []
    for _, x in df.iterrows():
        roof = x.get("roof"); indoor = 1 if roof in ("dome", "closed") else 0 if roof in ("outdoors", "open") else None
        f = lambda v: None if pd.isna(v) else (float(v) if isinstance(v, float) and not float(v).is_integer() else int(v))
        out.append([int(x.season), int(x.week), x.gameday, x.gametime if isinstance(x.gametime, str) else "13:00",
                    NFL_MAP.get(x.away_team, x.away_team), NFL_MAP.get(x.home_team, x.home_team),
                    f(x.away_score), f(x.home_score), f(x.spread_line), f(x.total_line), f(x.away_moneyline), f(x.home_moneyline),
                    int(x.div_game or 0), indoor, f(x.away_rest), f(x.home_rest), 1 if x.location == "Neutral" else 0])
        if indoor == 0 and not pd.isna(x.get("temp")) and not pd.isna(x.home_score):     # kickoff weather for played outdoor games
            NFL_WX[f"{x.gameday}|{out[-1][4]}|{out[-1][5]}"] = [int(x.temp), None if pd.isna(x.get("wind")) else int(x.wind)]
    log(f"NFL: {len(out)} games")
    return out

# ---------------------------------------------------------------- NBA / NHL / MLB / CFB (sportsdataverse)
def build_nba():
    cur = season_year(8) + 1  # file year = season end year
    games, names = [], {}
    for y in (cur - 2, cur - 1, cur):
        d = parquet(f"{SDV}/espn_nba_schedules/nba_schedule_{y}.parquet")
        if d is None: continue
        d = d[d.season_type == 2]
        for _, r in d.iterrows():
            a, h = NBA_MAP.get(r.away_abbreviation, r.away_abbreviation), NBA_MAP.get(r.home_abbreviation, r.home_abbreviation)
            if a not in NBA_DIV or h not in NBA_DIV: continue
            names[a], names[h] = r.away_display_name, r.home_display_name
            date, time_ = et(r.start_date); done = bool(r.status_type_completed)
            games.append(dict(season=int(r.season), date=date, time=time_, a=a, h=h, **{"as": int(r.away_score) if done else None},
                              hs=int(r.home_score) if done else None, div=1 if NBA_DIV[a] == NBA_DIV[h] else 0, neutral=1 if r.neutral_site else 0))
    log(f"NBA: {len(games)} games"); return add_rest(games), names

def build_nhl():
    cur = season_year(8) + 1
    games = []
    for y in (cur - 2, cur - 1, cur):
        d = parquet(f"{SDV}/nhl_schedules/nhl_schedule_{y}.parquet")
        if d is None: continue
        d = d[d.game_type == "R"]
        for _, r in d.iterrows():
            a, h = r.away_team_abbr, r.home_team_abbr
            if a not in NHL_DIV or h not in NHL_DIV: continue
            date, time_ = et(r.game_time); done = r.game_state in ("OFF", "FINAL")
            games.append(dict(season=int(r.season), date=date, time=time_, a=a, h=h, **{"as": int(r.away_score) if done else None},
                              hs=int(r.home_score) if done else None, div=1 if NHL_DIV[a] == NHL_DIV[h] else 0))
    log(f"NHL: {len(games)} games"); return add_rest(games)

def build_mlb():
    cur = season_year(3)
    games, names = [], {}
    for y in (cur - 2, cur - 1, cur):
        d = parquet(f"{SDV}/mlb_schedules/mlb_schedule_{y}.parquet")
        if d is None: continue
        d = d[d.game_type.isin(["R", "F", "D", "L", "W"])]
        for _, r in d.iterrows():
            a, h = MLB_NAME.get(r.away_team_name), MLB_NAME.get(r.home_team_name)
            if not a or not h: continue
            done = r.abstract_state == "Final" and nz(r.home_score) is not None
            if not done and r.detailed_state in ("Postponed", "Cancelled"): continue
            names[a], names[h] = r.away_team_name, r.home_team_name
            date, time_ = et(r.game_datetime)
            games.append(dict(season=int(y), date=date, time=time_, a=a, h=h, **{"as": int(r.away_score) if done else None},
                              hs=int(r.home_score) if done else None, div=1 if MLB_DIV[a] == MLB_DIV[h] else 0))
    log(f"MLB: {len(games)} games"); return add_rest(games), names

CFB_COORDS = {}
def build_cfb():
    cur = season_year(7)
    games, names, confs = [], {}, {}
    for y in range(cur - 3, cur + 1):
        m = parquet(f"{SDV}/cfb_matchup_line/cfb_matchup_line_{y}.parquet")
        s = parquet(f"{SDV}/cfb_schedules/cfb_schedules_{y}.parquet")
        if m is None: continue
        tm, tbd, rk = {}, {}, {}
        if s is not None:
            tm = dict(zip(s.game_id, s.start_date)); tbd = dict(zip(s.game_id, s.start_time_tbd))
            rk = {g: (nz(a), nz(h)) for g, a, h in zip(s.game_id, s.away_rank, s.home_rank)}
        for _, r in m.iterrows():
            a, h = r.away_abbreviation, r.home_abbreviation
            if not a or not h: continue
            st = tm.get(r.game_id)
            if st is None: date, time_ = str(r.start_date)[:10], "15:30"
            else:
                date, time_ = et(st)
                if tbd.get(r.game_id): time_ = "12:00"
            names[a], names[h] = r.away_team, r.home_team; confs[a], confs[h] = r.away_conference, r.home_conference
            done = nz(r.home_points) is not None and nz(r.away_points) is not None
            sp, tot = nz(r.spread), nz(r.over_under)
            ar, hr = rk.get(r.game_id, (None, None))
            g = dict(season=int(y), date=date, time=time_, a=a, h=h, **{"as": int(r.away_points) if done else None},
                     hs=int(r.home_points) if done else None, sl=-float(sp) if sp is not None else None,
                     tot=float(tot) if tot is not None else None, div=1 if r.conference_game else 0,
                     indoor=(1 if r.home_dome else 0) if not r.neutral_site else None, neutral=1 if r.neutral_site else 0,
                     ark=int(ar) if ar else None, hrk=int(hr) if hr else None)
            games.append(g)
            if not done and not r.neutral_site and not r.home_dome and nz(r.home_latitude) is not None:
                CFB_COORDS[f"cfb|{date}|{a}|{h}"] = (float(r.home_latitude), float(r.home_longitude), date, time_)
    log(f"CFB: {len(games)} games"); return add_rest(games), names, confs

# ---------------------------------------------------------------- ESPN line + results archive
ESPN_PATH = {"nba": "basketball/nba", "nhl": "hockey/nhl", "mlb": "baseball/mlb", "ncaab": "basketball/mens-college-basketball",
             "nfl": "football/nfl", "cfb": "football/college-football"}
ESPN_GROUPS = {"ncaab": 50, "cfb": 80}

SAMPLES = {}
def parse_odds(sport, comp, home_raw, away_raw):
    odds = (comp.get("odds") or [None])[0]
    if not odds: return None
    out = {"prov": (odds.get("provider") or {}).get("name"), "tot": nz(odds.get("overUnder"))}
    def _num(v):
        if v in (None, ""): return None
        v = str(v).strip().upper()
        if v in ("EVEN", "EV"): return 100
        try: return int(float(v.replace("+", "")))
        except Exception: return None
    def pair(block, a, b):
        """Both sides' prices from the same stage (close, else current, else open). Mixing one side's opener with the
        other side's current price makes a price pair no book ever offered (e.g. -520 / +650) and a fake edge."""
        for stage in ("close", "current", "open"):
            x = _num(((block.get(a) or {}).get(stage) or {}).get("odds")); y = _num(((block.get(b) or {}).get(stage) or {}).get("odds"))
            if x is not None and y is not None: return x, y
        return None, None
    out["oo"], out["uo"] = pair(odds.get("total") or {}, "over", "under")
    hml = (odds.get("homeTeamOdds") or {}).get("moneyLine"); aml = (odds.get("awayTeamOdds") or {}).get("moneyLine")
    if hml is None or aml is None:                       # newer ESPN format: odds.moneyline.home.close.odds = "-148"
        hml, aml = pair(odds.get("moneyline") or {}, "home", "away")
    if hml is not None and aml is not None and not (1.0 <= _imp(hml) + _imp(aml) <= 1.15):
        hml = aml = None                                 # not a real two-sided price (no vig or far too much): don't use it
    out["hml"], out["aml"] = hml, aml
    if not SAMPLES.get(sport): SAMPLES[sport] = odds      # one raw example per sport, saved for checking
    if sport in ("nba", "ncaab", "nfl", "cfb"):
        det = (odds.get("details") or "").strip()
        try:
            if det.upper() in ("EVEN", "PK", "PICK", "PICK'EM"): out["sl"] = 0.0
            elif det:
                fav, val = det.split()[0], float(det.split()[-1])
                home_line = val if fav == home_raw else -val if fav == away_raw else None
                if home_line is not None: out["sl"] = -home_line   # sl > 0 means home favored
        except Exception: pass
    return out

def espn_archive(sport):
    lines = load(f"lines_{sport}.json", {})
    results = load("results_ncaab.json", {}) if sport == "ncaab" else None
    names = load("names_ncaab.json", {}) if sport == "ncaab" else None
    n = 0
    for off in (-1, 0, 1):
        day = TODAY_ET + dt.timedelta(days=off)
        params = {"dates": day.strftime("%Y%m%d"), "limit": 500}
        if sport in ESPN_GROUPS: params["groups"] = ESPN_GROUPS[sport]
        js = get_json(f"{ESPN}/{ESPN_PATH[sport]}/scoreboard", params)
        if not js: continue
        for ev in js.get("events", []):
            try:
                comp = ev["competitions"][0]
                home = next(c for c in comp["competitors"] if c["homeAway"] == "home")
                away = next(c for c in comp["competitors"] if c["homeAway"] == "away")
                hr_, ar_ = home["team"]["abbreviation"], away["team"]["abbreviation"]
                h, a = espn_ab(sport, hr_), espn_ab(sport, ar_)
                date, time_ = et(ev["date"])
                key = f"{date}|{a}|{h}"
                state = ((comp.get("status") or {}).get("type") or {}).get("state")
                if state == "pre":
                    o = parse_odds(sport, comp, hr_, ar_)
                    if o and (o.get("tot") is not None or o.get("sl") is not None or o.get("hml") is not None):
                        o["ts"] = NOW.isoformat(timespec="minutes"); o["start"] = ev["date"]; lines[key] = o; n += 1
                if state == "post":
                    try: FINALS[f"{sport}|{key}"] = [int(away.get("score") or 0), int(home.get("score") or 0)]
                    except Exception: pass
                if sport == "ncaab":
                    names[a] = away["team"].get("shortDisplayName") or away["team"].get("displayName") or a
                    names[h] = home["team"].get("shortDisplayName") or home["team"].get("displayName") or h
                    done = state == "post"
                    yr = int(date[:4]) + (1 if int(date[5:7]) >= 8 else 0)
                    results[key] = dict(season=yr, date=date, time=time_, a=a, h=h, neutral=1 if comp.get("neutralSite") else 0,
                                        **{"as": int(away.get("score") or 0) if done else None}, hs=int(home.get("score") or 0) if done else None)
            except Exception as e:
                log(f"  skip event in {sport}: {e}")
    save(f"lines_{sport}.json", lines)
    if sport == "ncaab": save("results_ncaab.json", results); save("names_ncaab.json", names)
    log(f"ESPN {sport}: saved {n} pregame lines (archive {len(lines)})")
    return lines

def merge_lines(games, lines):
    hit = 0
    for g in games:
        o = lines.get(f"{g['date']}|{g['a']}|{g['h']}")
        if not o: continue
        if o.get("sl") is not None: g["sl"] = o["sl"]
        if o.get("tot") is not None: g["tot"] = float(o["tot"])
        if o.get("hml") is not None: g["hml"], g["aml"] = o["hml"], o.get("aml")
        if g.get("as") is not None: hit += 1
    return hit

# ---------------------------------------------------------------- injuries
INJ_PATH = {"nfl": "football/nfl", "nba": "basketball/nba", "nhl": "hockey/nhl", "mlb": "baseball/mlb"}
def injuries(sport, name_to_ab):
    js = get_json(f"{ESPN}/{INJ_PATH[sport]}/injuries")
    out = {}
    if not js: return out
    for team in js.get("injuries", []) or []:
        tab = ((team.get("team") or {}).get("abbreviation")) or name_to_ab.get(team.get("displayName"))
        for it in team.get("injuries", []) or []:
            ath = it.get("athlete") or {}
            ab = espn_ab(sport, ((ath.get("team") or {}).get("abbreviation")) or tab or "")
            if not ab: continue
            out.setdefault(ab, []).append({"n": ath.get("displayName") or ath.get("fullName") or "?",
                                           "p": (ath.get("position") or {}).get("abbreviation") or "",
                                           "s": it.get("status") or (it.get("type") or {}).get("description") or "",
                                           "d": (it.get("shortComment") or "")[:140]})
    log(f"Injuries {sport}: {sum(len(v) for v in out.values())} players")
    return out

# Tag-and-track: every new pick records who was Out / Doubtful / Questionable on each team when it was made. Data only.
INJ = {}
INJ_STATUSES = ("out", "doubtful", "questionable", "day-to-day", "injured reserve", "suspension")
def injury_tag(sp, key):
    if sp not in INJ: return None
    _, _, a, h = key.split("|")
    pick = lambda ab: [[x["n"], x.get("p", ""), x["s"]] for x in INJ[sp].get(ab, []) if (x.get("s") or "").lower().startswith(INJ_STATUSES)]
    return {"a": pick(a), "h": pick(h), "at": NOW.isoformat(timespec="minutes")}
def player_injury(sp, name):
    nm = _pname(name)
    for lst in (INJ.get(sp) or {}).values():
        for x in lst:
            if _pname(x["n"]) == nm: return x["s"]
    return None

# ---------------------------------------------------------------- weather (Open-Meteo, outdoor football)
NFL_OUTDOOR = {"BAL":(39.278,-76.623),"BUF":(42.774,-78.787),"CAR":(35.226,-80.853),"CHI":(41.862,-87.617),"CIN":(39.095,-84.516),
  "CLE":(41.506,-81.699),"DEN":(39.744,-105.020),"GB":(44.501,-88.062),"JAX":(30.324,-81.637),"KC":(39.049,-94.484),"MIA":(25.958,-80.239),
  "NE":(42.091,-71.264),"NYG":(40.813,-74.074),"NYJ":(40.813,-74.074),"PHI":(39.901,-75.168),"PIT":(40.447,-80.016),"SF":(37.403,-121.970),
  "SEA":(47.595,-122.332),"TB":(27.976,-82.503),"TEN":(36.166,-86.771),"WSH":(38.908,-76.864)}
def weather(nfl_rows):
    spots = dict(CFB_COORDS)
    lim = TODAY_ET + dt.timedelta(days=7)
    for r in nfl_rows or []:
        if r[6] is not None or r[16]: continue
        d = dt.date.fromisoformat(r[2])
        if not (TODAY_ET <= d <= lim) or r[5] not in NFL_OUTDOOR: continue
        lat, lon = NFL_OUTDOOR[r[5]]; spots[f"nfl|{r[2]}|{r[4]}|{r[5]}"] = (lat, lon, r[2], r[3])
    out = {}
    # one request per batch of stadiums for the whole week (NFL first), instead of one request per game
    items = sorted(((k, v) for k, v in spots.items() if TODAY_ET <= dt.date.fromisoformat(v[2]) <= lim), key=lambda kv: (not kv[0].startswith("nfl"), kv[1][2]))
    for i0 in range(0, len(items), 40):
        chunk = items[i0:i0 + 40]
        r = get("https://api.open-meteo.com/v1/forecast", {"latitude": ",".join(str(v[0]) for _, v in chunk), "longitude": ",".join(str(v[1]) for _, v in chunk),
              "hourly": "temperature_2m,wind_speed_10m,precipitation_probability", "temperature_unit": "fahrenheit",
              "wind_speed_unit": "mph", "timezone": "America/New_York", "start_date": TODAY_ET.isoformat(), "end_date": lim.isoformat()}, tries=2, timeout=20)
        try: js = r.json() if r is not None else None
        except Exception: js = None
        if js is None:
            log(f"Weather: batch {i0 // 40 + 1} failed"); continue
        if isinstance(js, dict): js = [js]
        for (key, (lat, lon, date, time_)), res in zip(chunk, js):
            H = (res or {}).get("hourly") or {}
            hrs = H.get("time", []); want = f"{date}T{time_[:2]}:00"
            if want not in hrs: continue
            i = hrs.index(want)
            out[key] = {"temp": H["temperature_2m"][i], "wind": H["wind_speed_10m"][i],
                        "rain": (H.get("precipitation_probability") or [None] * (i + 1))[i]}
        time.sleep(1)
    log(f"Weather: {len(out)} outdoor games")
    return out

# ---------------------------------------------------------------- live odds and player props (The Odds API), with hard credit limits
# Cost rules (Odds API v4 docs): game lines = markets x regions per request (up to 10 books = 1 region), so 3 credits per
# league per pull no matter how many games; event odds (props) = prop markets returned x regions, per game; /sports and
# /events are free; empty responses are free. Every response carries x-requests-used / x-requests-remaining headers.
ODDS_BASE = "https://api.the-odds-api.com/v4"
ODDS_BOOKS = "hardrockbet_fl,draftkings,fanduel,betmgm,williamhill_us,pinnacle"   # 6 books = 1 region (up to 10 cost the same)
ODDS_LINE_SPORTS = {"nfl": "americanfootball_nfl", "nhl": "icehockey_nhl", "nba": "basketball_nba", "cfb": "americanfootball_ncaaf",
                    "ncaab": "basketball_ncaab", "epl": "soccer_epl", "laliga": "soccer_spain_la_liga", "seriea": "soccer_italy_serie_a",
                    "bundesliga": "soccer_germany_bundesliga", "ligue1": "soccer_france_ligue_one"}
ODDS_APP_SPORTS = ("nfl", "nhl")                  # leagues the app's odds screens read from the bundle (all leagues are saved to odds.json)
PROP_SPORTS = {
    "nfl": ("americanfootball_nfl", {"player_pass_yds": "Pass yards", "player_pass_tds": "Pass TDs", "player_rush_yds": "Rush yards",
            "player_reception_yds": "Receiving yards", "player_receptions": "Receptions", "player_anytime_td": "Anytime TD"}),
    "nba": ("basketball_nba", {"player_points": "Points", "player_rebounds": "Rebounds", "player_assists": "Assists",
            "player_threes": "Threes made", "player_points_rebounds_assists": "Pts + reb + ast"}),
    "nhl": ("icehockey_nhl", {"player_shots_on_goal": "Shots on goal", "player_points": "Points", "player_assists": "Assists",
            "player_goals": "Goals", "player_total_saves": "Saves"}),
}
US_BOOKS = {"hardrockbet_fl": "HR", "draftkings": "DK", "fanduel": "FD", "betmgm": "MGM", "williamhill_us": "CZR"}
PROP_BOOKS = dict(US_BOOKS, pinnacle="PIN")
LINES_EVERY_H = float(os.environ.get("ODDS_LINES_EVERY_HOURS", "3"))
ODDS_BUDGET = int(os.environ.get("ODDS_MONTHLY_BUDGET", "18000"))    # stop paid pulls once this many credits are used this month
ODDS_RESERVE = int(os.environ.get("ODDS_RESERVE", "1500"))           # ...or when fewer than this are left on the plan
PROP_AM_HOUR = 9                                                    # morning props pull (ET); second pull 60-120 min before start
PROP_PICKS_PER_DAY, PROP_MIN_EV, PROP_MIN_BOOKS = 5, 0.03, 3

class OddsAPI:
    """Every Odds API request goes through here: one try (no retries, so nothing is paid twice), the plan's own
    used/remaining counters checked before each paid call, and every credit logged."""
    def __init__(self, key):
        self.key, self.used, self.remaining, self.spent, self.blocked = key, None, None, 0, None
        r = self._get("/sports", {})                                 # free: just reads the plan's counters
        if r is None: self.blocked = self.blocked or "could not reach The Odds API"
    def _get(self, path, params):
        try: r = requests.get(ODDS_BASE + path, params={"apiKey": self.key, **params}, headers=UA, timeout=30)
        except Exception as e:
            log(f"  Odds API error on {path}: {e}"); return None
        h = r.headers
        try:
            if h.get("x-requests-used") is not None: self.used = int(float(h["x-requests-used"]))
            if h.get("x-requests-remaining") is not None: self.remaining = int(float(h["x-requests-remaining"]))
            self.spent += int(float(h.get("x-requests-last") or 0))
        except Exception: pass
        if r.status_code != 200:
            msg = r.text[:160].replace(self.key, "***")
            log(f"  Odds API {r.status_code} on {path}: {msg}")
            if r.status_code in (401, 429) or "OUT_OF_USAGE" in msg: self.blocked = f"Odds API {r.status_code}"
            return None
        try: return r.json()
        except Exception: return None
    def can_spend(self, est):
        if self.blocked: return False
        if self.used is not None and self.used + est > ODDS_BUDGET:
            self.blocked = f"monthly budget reached ({self.used} of {ODDS_BUDGET} used)"; return False
        if self.remaining is not None and self.remaining - est < ODDS_RESERVE:
            self.blocked = f"reserve reached ({self.remaining} left, keeping {ODDS_RESERVE})"; return False
        return True
    def paid(self, path, params, est):
        if not self.can_spend(est): return None
        return self._get(path, params)
    def free(self, path, params=None):
        return None if self.blocked and "Odds API 401" in self.blocked else self._get(path, params or {})

def _novig(o, u):
    a, b = _imp(o), _imp(u); return a / (a + b)

def compact_props(ev, sp):
    """Event odds -> rows [market label, player, line, {book: [over, under]}]"""
    names = PROP_SPORTS[sp][1]; rows = {}
    for b in ev.get("bookmakers") or []:
        bk = PROP_BOOKS.get(b.get("key"))
        if not bk: continue
        for m in b.get("markets") or []:
            lab = names.get(m.get("key"))
            if not lab: continue
            for o in m.get("outcomes") or []:
                pl = o.get("description") or ""
                if not pl or re.search(r" D/ST$| Defense$", pl): continue
                pt = o.get("point") if o.get("point") is not None else 0.5
                r = rows.setdefault((lab, pl, pt), [lab, pl, pt, {}])
                side = 0 if o.get("name") in ("Over", "Yes") else 1
                r[3].setdefault(bk, [None, None])[side] = o.get("price")
    return list(rows.values())

def prop_fair(books):
    """No-vig chance of the Over: Pinnacle's when it has both sides (the sharp price), else the average across books."""
    pin = books.get("PIN")
    if pin and pin[0] is not None and pin[1] is not None: return _novig(*pin), "PIN"
    both = [v for v in books.values() if v[0] is not None and v[1] is not None]
    return (sum(_novig(*v) for v in both) / len(both), "avg") if both else (None, None)

def odds():
    """Game lines every LINES_EVERY_H hours for every league, plus NFL/NBA/NHL props twice per game. Returns (bundle odds, time)."""
    key = os.environ.get("ODDS_API_KEY", "").strip()
    meta = load("odds_meta.json", {})
    if not key:
        allodds = load("odds.json", {}) or {}
        return {k: v for k, v in allodds.items() if k in ODDS_APP_SPORTS}, meta.get("last")
    api = OddsAPI(key)
    # 1. game lines: one pull per time slot. The slot is written down before any request, so a re-run, a push or a
    #    manual run inside the same slot never pulls again.
    slot = int(NOW.timestamp() // (LINES_EVERY_H * 3600))
    allodds = load("odds.json", {})
    if meta.get("lines_slot") != slot and api.can_spend(3 * len(ODDS_LINE_SPORTS)):
        meta["lines_slot"] = slot; save("odds_meta.json", meta)
        got = 0
        for sp, k in ODDS_LINE_SPORTS.items():
            js = api.paid(f"/sports/{k}/odds", {"regions": "us", "markets": "h2h,spreads,totals", "oddsFormat": "american", "bookmakers": ODDS_BOOKS}, 3)
            if isinstance(js, list): allodds[sp] = js; got += 1
        if got:
            save("odds.json", allodds); meta["last"] = NOW.isoformat()
    # 2. player props
    try: props_pull(api, meta)
    except Exception: log(f"props failed:\n{traceback.format_exc()}")
    meta["used"], meta["remaining"], meta["checked"] = api.used, api.remaining, NOW.isoformat(timespec="minutes")
    save("odds_meta.json", meta)
    log(f"Odds API: {api.spent} credits this run; plan used {api.used}, remaining {api.remaining}; budget {ODDS_BUDGET}, reserve {ODDS_RESERVE}"
        + (f"; paused: {api.blocked}" if api.blocked else ""))
    return {k: v for k, v in allodds.items() if k in ODDS_APP_SPORTS}, meta.get("last")

ODDSX_GROUPS = {"nba": ["nba"], "cfb": ["cfb"], "ncaab": ["ncaab"], "soccer": ["epl", "laliga", "seriea", "bundesliga", "ligue1"]}
def odds_more():
    """Game lines for the leagues the app shows from free data (NBA, college, soccer), trimmed for the bundle so their
    Games cards can show every sportsbook side by side. Reads what odds() saved; costs no credits."""
    allodds = load("odds.json", {}) or {}
    out = {}
    for app_sp, keys in ODDSX_GROUPS.items():
        evs = []
        for k in keys:
            for e in allodds.get(k) or []:
                if dt.datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")) < NOW - dt.timedelta(hours=4): continue
                evs.append({"id": e["id"], "commence_time": e["commence_time"], "home_team": e["home_team"], "away_team": e["away_team"],
                            "bookmakers": [{"key": b["key"], "markets": [{"key": m["key"], "outcomes": m["outcomes"]} for m in b.get("markets") or []]}
                                           for b in e.get("bookmakers") or []]})
        if evs: out[app_sp] = evs
    return out

def props_pull(api, meta):
    P = load("props.json", {"events": {}})
    E = P["events"]
    now_et = NOW.astimezone(ET)
    for sp, (k, names) in PROP_SPORTS.items():
        evs = api.free(f"/sports/{k}/events")
        if not isinstance(evs, list): continue
        for ev in evs:
            st = dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            mins = (st - NOW).total_seconds() / 60
            if mins < 20 or mins > 36 * 60: continue
            rec = E.setdefault(ev["id"], {"sp": sp, "home": ev["home_team"], "away": ev["away_team"], "start": ev["commence_time"], "pulls": {}})
            rec["start"] = ev["commence_time"]
            stage = None
            if mins <= 120 and "pre" not in rec["pulls"]: stage = "pre"
            elif (st.astimezone(ET).date() == now_et.date() and now_et.hour >= PROP_AM_HOUR and mins > 120
                  and "am" not in rec["pulls"]): stage = "am"
            if not stage: continue
            rec["pulls"][stage] = NOW.isoformat(timespec="minutes")         # written down first: never pulled twice
            save("props.json", P)
            js = api.paid(f"/sports/{k}/events/{ev['id']}/odds", {"regions": "us", "markets": ",".join(names), "oddsFormat": "american",
                          "bookmakers": ",".join(PROP_BOOKS)}, len(names))
            if isinstance(js, dict) and js.get("bookmakers"):
                rec["rows"] = compact_props(js, sp); rec["updated"] = NOW.isoformat(timespec="minutes")
                if stage == "pre": rec["close"] = rec["rows"]
    cut = (NOW - dt.timedelta(days=3)).isoformat()
    P["events"] = {i: r for i, r in E.items() if r["start"] >= cut}
    save("props.json", P)
    n = {sp: sum(1 for r in P["events"].values() if r["sp"] == sp and r.get("rows")) for sp in PROP_SPORTS}
    log(f"Props: games with lines {n}")

def props_bundle():
    """Upcoming games' prop rows for the app."""
    P = load("props.json", {"events": {}})
    out = {}
    for i, r in P["events"].items():
        if not r.get("rows") or dt.datetime.fromisoformat(r["start"].replace("Z", "+00:00")) <= NOW: continue
        out[i] = {k: r[k] for k in ("sp", "home", "away", "start", "updated", "rows")}
    return out

# ---------------------------------------------------------------- props test: daily top prop picks, graded from ESPN box scores
def _pname(n):
    import unicodedata
    n = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[.'\-]", " ", n); n = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", n)
    return " ".join(n.split())

def prop_candidates(P):
    out = []
    for eid, r in P["events"].items():
        if not r.get("rows") or "am" not in r["pulls"]: continue
        st = dt.datetime.fromisoformat(r["start"].replace("Z", "+00:00"))
        if st.astimezone(ET).date() != TODAY_ET or (st - NOW).total_seconds() < 1800: continue
        for lab, pl, pt, books in r["rows"]:
            if lab == "Anytime TD": continue                              # one-sided market: no clean fair price
            if sum(1 for v in books.values() if v[0] is not None and v[1] is not None) < PROP_MIN_BOOKS: continue
            fair, src = prop_fair(books)
            if fair is None: continue
            for side, i, p in (("over", 0, fair), ("under", 1, 1 - fair)):
                # Hard Rock is the book Derek can bet in Florida: use its price whenever it has the line, else the best other US book
                hr = (books.get("HR") or [None, None])[i]
                best = ("HR", hr) if hr is not None else max(((bk, v[i]) for bk, v in books.items() if bk in US_BOOKS.values() and v[i] is not None), key=lambda t: _dec(t[1]), default=None)
                if not best or not (-200 <= best[1] <= 200): continue
                ev = p * _dec(best[1]) - 1
                if ev >= PROP_MIN_EV:
                    out.append({"strat": "prop", "eid": eid, "sport": r["sp"], "home": r["home"], "away": r["away"], "mkt": lab, "player": pl,
                                "line": pt, "side": side, "odds": best[1], "book": best[0], "fair": round(p, 3), "fair_src": src,
                                "edge": round(ev, 3), "start": r["start"], "at": NOW.isoformat(timespec="minutes")})
    return out

def espn_box(sp, home, away, start):
    """Player stats {name: {stat: value}} from ESPN's box score, or None if the game isn't final."""
    day = dt.datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(ET).strftime("%Y%m%d")
    js = get_json(f"{ESPN}/{ESPN_PATH[sp]}/scoreboard", {"dates": day})
    nk = lambda s: (s or "").split()[-1].lower()
    ev = None
    for e in (js or {}).get("events", []):
        comp = e["competitions"][0]; cs = {c["homeAway"]: c["team"].get("displayName") or "" for c in comp["competitors"]}
        if nk(cs.get("home")) == nk(home) and nk(cs.get("away")) == nk(away): ev = e; break
    if not ev or ((ev["competitions"][0].get("status") or {}).get("type") or {}).get("state") != "post": return None
    s = get_json(f"{ESPN}/{ESPN_PATH[sp]}/summary", {"event": ev["id"]})
    out = {}
    for team in ((s or {}).get("boxscore") or {}).get("players", []):
        for g in team.get("statistics", []):
            keys = g.get("keys") or []
            for a in g.get("athletes", []):
                if a.get("didNotPlay") or not a.get("stats"): continue
                nm = _pname((a.get("athlete") or {}).get("displayName") or "")
                d = out.setdefault(nm, {})
                for k, v in zip(keys, a["stats"]):
                    k = re.split(r"[-/]", k)[0]                      # "threePointFieldGoalsMade-threePointFieldGoalsAttempted" -> made
                    try: d[f"{g.get('name') or ''}.{k}"] = float(re.split(r"[-/]", str(v))[0])
                    except Exception: pass
    return out

def prop_value(sp, mkt, d):
    g = lambda k: d.get(k, 0.0)
    if sp == "nba":
        pts, reb, ast, thr = g(".points"), g(".rebounds"), g(".assists"), g(".threePointFieldGoalsMade")
        return {"Points": pts, "Rebounds": reb, "Assists": ast, "Threes made": thr, "Pts + reb + ast": pts + reb + ast}.get(mkt)
    if sp == "nhl":
        sk = lambda k: g(f"forwards.{k}") + g(f"defenses.{k}") + g(f"skaters.{k}")
        return {"Shots on goal": sk("shotsTotal"), "Goals": sk("goals"), "Assists": sk("assists"), "Points": sk("goals") + sk("assists"),
                "Saves": g("goalies.saves")}.get(mkt)
    if sp == "nfl":
        return {"Pass yards": g("passing.passingYards"), "Pass TDs": g("passing.passingTouchdowns"), "Rush yards": g("rushing.rushingYards"),
                "Receiving yards": g("receiving.receivingYards"), "Receptions": g("receiving.receptions"),
                "Anytime TD": g("rushing.rushingTouchdowns") + g("receiving.receivingTouchdowns")}.get(mkt)

def prop_picks_run():
    P = load("props.json", {"events": {}})
    T = load("prop_picks.json", None) or {"start": NOW.isoformat(timespec="minutes"), "picks": []}
    picks = T["picks"]; new = []
    # 1. once a day, after the morning props pull: the day's top 5 by edge (one per player, two per game, never both sides)
    today = TODAY_ET.isoformat()
    if PROP_AM_HOUR <= NOW.astimezone(ET).hour < PROP_AM_HOUR + 2 and not any(p.get("day") == today for p in picks):
        cands = sorted(prop_candidates(P), key=lambda c: -c["edge"])
        if cands:
            per_game = {}; players = set()
            for c in cands:
                if c["player"] in players or per_game.get(c["eid"], 0) >= 2: continue
                c["day"] = today; new.append(c); players.add(c["player"]); per_game[c["eid"]] = per_game.get(c["eid"], 0) + 1
                if len(new) >= PROP_PICKS_PER_DAY: break
    for p in new: p["inj_status"] = player_injury(p["sport"], p["player"]) or "not listed"
    picks.extend(new)
    # 2. closing price from the pre-game pull, then grade from the box score
    boxes, graded = {}, 0
    for p in picks:
        r = P["events"].get(p["eid"]) or {}
        if p.get("close_fair") is None and r.get("close"):
            for lab, pl, pt, books in r["close"]:
                if lab == p["mkt"] and pl == p["player"] and pt == p["line"]:
                    f, _ = prop_fair(books)
                    if f is not None:
                        p["close_fair"] = round(f if p["side"] == "over" else 1 - f, 3)
                        p["clv"] = round(p["close_fair"] * _dec(p["odds"]) - 1, 3)      # value of our price at the closing fair chance
                    co = (books.get(p["book"]) or [None, None])[0 if p["side"] == "over" else 1]
                    if co is not None: p["close"] = co
        if p.get("result") or dt.datetime.fromisoformat(p["start"].replace("Z", "+00:00")) > NOW - dt.timedelta(hours=2.5): continue
        if p["eid"] not in boxes: boxes[p["eid"]] = espn_box(p["sport"], p["home"], p["away"], p["start"])
        box = boxes[p["eid"]]
        if box is None:
            if NOW - dt.datetime.fromisoformat(p["start"].replace("Z", "+00:00")) > dt.timedelta(days=2): p["result"], p["units"] = "void", 0.0
            continue
        nm = _pname(p["player"]); d = box.get(nm)
        if d is None:                                                     # initial + last name fallback
            parts = nm.split()
            d = next((v for k, v in box.items() if k.split() and parts and k.split()[-1] == parts[-1] and k[0] == nm[0]), None)
        if d is None: p["result"], p["units"] = "void", 0.0; graded += 1; continue      # didn't play: no action
        v = prop_value(p["sport"], p["mkt"], d); p["actual"] = v
        res = "push" if v == p["line"] else "win" if (v > p["line"]) == (p["side"] == "over") else "loss"
        p["result"] = res; p["units"] = round(_dec(p["odds"]) - 1, 3) if res == "win" else -1.0 if res == "loss" else 0.0
        graded += 1
    save("prop_picks.json", T)
    log(f"Prop picks: {len(new)} new, {graded} graded, {len(picks)} total")
    return T


# ---------------------------------------------------------------- Kalshi + Polymarket
NFL_FULL = {"ARI":"Arizona Cardinals","ATL":"Atlanta Falcons","BAL":"Baltimore Ravens","BUF":"Buffalo Bills","CAR":"Carolina Panthers","CHI":"Chicago Bears","CIN":"Cincinnati Bengals","CLE":"Cleveland Browns","DAL":"Dallas Cowboys","DEN":"Denver Broncos","DET":"Detroit Lions","GB":"Green Bay Packers","HOU":"Houston Texans","IND":"Indianapolis Colts","JAX":"Jacksonville Jaguars","KC":"Kansas City Chiefs","LV":"Las Vegas Raiders","LAC":"Los Angeles Chargers","LAR":"Los Angeles Rams","MIA":"Miami Dolphins","MIN":"Minnesota Vikings","NE":"New England Patriots","NO":"New Orleans Saints","NYG":"New York Giants","NYJ":"New York Jets","PHI":"Philadelphia Eagles","PIT":"Pittsburgh Steelers","SF":"San Francisco 49ers","SEA":"Seattle Seahawks","TB":"Tampa Bay Buccaneers","TEN":"Tennessee Titans","WSH":"Washington Commanders"}
NHL_FULL = {"ANA":"Anaheim Ducks","BOS":"Boston Bruins","BUF":"Buffalo Sabres","CGY":"Calgary Flames","CAR":"Carolina Hurricanes","CHI":"Chicago Blackhawks","COL":"Colorado Avalanche","CBJ":"Columbus Blue Jackets","DAL":"Dallas Stars","DET":"Detroit Red Wings","EDM":"Edmonton Oilers","FLA":"Florida Panthers","LAK":"Los Angeles Kings","MIN":"Minnesota Wild","MTL":"Montreal Canadiens","NSH":"Nashville Predators","NJD":"New Jersey Devils","NYI":"New York Islanders","NYR":"New York Rangers","OTT":"Ottawa Senators","PHI":"Philadelphia Flyers","PIT":"Pittsburgh Penguins","SJS":"San Jose Sharks","SEA":"Seattle Kraken","STL":"St. Louis Blues","TBL":"Tampa Bay Lightning","TOR":"Toronto Maple Leafs","UTA":"Utah Mammoth","VAN":"Vancouver Canucks","VGK":"Vegas Golden Knights","WSH":"Washington Capitals","WPG":"Winnipeg Jets"}
TWO = ("Maple Leafs","Red Wings","Blue Jackets","Golden Knights","Red Sox","White Sox","Blue Jays","Trail Blazers")
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_SERIES = {"nfl":"KXNFLGAME","nhl":"KXNHLGAME","nba":"KXNBAGAME","mlb":"KXMLBGAME","cfb":"KXNCAAFGAME","ncaab":"KXNCAAMBGAME"}
POLY = "https://gamma-api.polymarket.com"
POLY_TAGS = {"nfl":["nfl"],"nhl":["nhl"],"nba":["nba"],"mlb":["mlb"],"cfb":["college-football","ncaaf","cfb","ncaa-football"],"ncaab":["ncaab","cbb","college-basketball"]}
MONTHS = {m:i for i,m in enumerate(["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"],1)}

def team_tokens(ab, full):
    full = full or ab
    toks = {ab.lower(), full.lower()}
    nick = next((t for t in TWO if full.endswith(t)), full.split()[-1])
    city = full[: len(full) - len(nick)].strip()
    for t in (nick, city): 
        if t: toks.add(t.lower())
    return toks

def same_team(x, toks):
    x = (x or "").strip().lower()
    if not x: return False
    if x in toks: return True
    return any(len(t) >= 4 and (t in x or (len(x) >= 4 and x in t)) for t in toks)

def candidates(sport, games, names):
    lo, hi = TODAY_ET - dt.timedelta(days=1), TODAY_ET + dt.timedelta(days=8)
    out = []
    for g in games:
        d = dt.date.fromisoformat(g["date"])
        if lo <= d <= hi and g.get("as") is None:
            out.append(dict(date=g["date"], time=g.get("time"), a=g["a"], h=g["h"],
                            ta=team_tokens(g["a"], names.get(g["a"])), th=team_tokens(g["h"], names.get(g["h"]))))
    return out

GENERIC = {"state", "tech", "university", "college", "city", "saint", "st", "st.", "the"}
def _abbr_eq(a, b):
    """'w carolina' == 'western carolina', 'kansas st' == 'kansas state'."""
    wa, wb = a.replace(".", "").split(), b.replace(".", "").split()
    if len(wa) != len(wb): return False
    ok = lambda p, q: p == q or (len(p) == 1 and q.startswith(p)) or ({p, q} == {"st", "state"})
    return all(ok(p, q) or ok(q, p) for p, q in zip(wa, wb))

def _fit(x, toks, ab=""):
    """How specifically a name fits a team (higher = more specific). Generic words ("State") never count alone; only the
    team's code or full name may match inside a longer word ("conn" in "UConn"), so "South" doesn't fit "Southern"."""
    x = (x or "").strip().lower()
    if not x: return 0
    if x in toks: return 300
    full = max(toks, key=len); words = x.split()
    for s_ in ([x, " ".join(words[:-1])] if len(words) >= 2 else [x]):
        if s_ == full: return 250
        if _abbr_eq(s_, full): return 240
    fw = full.split()
    if len(words) >= 2 and len(fw) >= 2 and words[-1] == fw[-1] and words[-1] not in GENERIC: return 200
    best = 0
    for t in toks:
        if not t or t in GENERIC or len(t) < 4: continue
        if re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", x): best = max(best, len(t))
        elif t in (ab.lower(), full) and t in x: best = max(best, len(t))
    return best

def side_of(strs, c, with_fit=False):
    """Which team of game c these names point to: "a", "h" or None (a tie counts for neither)."""
    fa = max((_fit(x, c["ta"], c.get("a", "")) for x in strs), default=0); fh = max((_fit(x, c["th"], c.get("h", "")) for x in strs), default=0)
    side = "a" if fa > fh else "h" if fh > fa else None
    return (side, max(fa, fh)) if with_fit else side

def pick_game(cands, date, groups):
    """groups: one list of names per team. A game matches only if one group points to its away team and another to its
    home team. Same-day games first, then the closest fit; an exact tie matches nothing rather than guessing."""
    best, tie = None, False
    for c in cands:
        if date and abs((dt.date.fromisoformat(c["date"]) - dt.date.fromisoformat(date)).days) > 1: continue
        res = [side_of(g, c, True) for g in groups]
        fa = max((f for s_, f in res if s_ == "a"), default=None); fh = max((f for s_, f in res if s_ == "h"), default=None)
        if fa is None or fh is None: continue
        score = (0 if c["date"] == date else 1, -(fa + fh))
        if best is None or score < best[0]: best, tie = (score, c), False
        elif score == best[0]: tie = True
    return best[1] if best and not tie else None

def kalshi(sport, cands):
    out = {}
    if sport not in KALSHI_SERIES or not cands: return out
    cursor, pages = None, 0
    while pages < 5:
        params = {"series_ticker": KALSHI_SERIES[sport], "status": "open", "with_nested_markets": "true", "limit": 200}
        if cursor: params["cursor"] = cursor
        js = get_json(f"{KALSHI}/events", params); pages += 1
        if not js: break
        for ev in js.get("events", []) or []:
            mk = ev.get("markets") or []
            m_ = re.search(r"-(\d{2})([A-Z]{3})(\d{2})", ev.get("event_ticker", ""))
            date = f"20{m_.group(1)}-{MONTHS.get(m_.group(2),1):02d}-{m_.group(3)}" if m_ else None
            groups = [[m.get("ticker", "").rsplit("-", 1)[-1], m.get("yes_sub_title") or ""] for m in mk]
            g = pick_game(cands, date, groups)
            if not g: continue
            rec = {"vol": 0}
            for m in mk:
                code, sub = m.get("ticker", "").rsplit("-", 1)[-1], m.get("yes_sub_title") or ""
                side = side_of([code, sub], g)
                if not side: continue
                f = lambda k: float(m.get(k) or 0)
                bid, ask, last = f("yes_bid_dollars"), f("yes_ask_dollars"), f("last_price_dollars")
                if not (bid or ask or last):  # older cent fields
                    bid, ask, last = (m.get("yes_bid") or 0)/100, (m.get("yes_ask") or 0)/100, (m.get("last_price") or 0)/100
                rec[side] = {"bid": bid, "ask": ask, "last": last, "t": m.get("ticker")}
                rec["vol"] += int(float(m.get("volume_fp") or m.get("volume") or 0))
            if "a" in rec or "h" in rec:
                out[f"{g['date']}|{g['a']}|{g['h']}"] = rec
        cursor = js.get("cursor")
        if not cursor: break
    log(f"Kalshi {sport}: {len(out)} games matched")
    return out

def polymarket(sport, cands):
    out = {}
    if not cands: return out
    for tag in POLY_TAGS.get(sport, []):
        js = []
        for off in (0, 300, 600, 900):
            page = get_json(f"{POLY}/events", {"tag_slug": tag, "active": "true", "closed": "false", "limit": 300, "offset": off,
                                               "end_date_min": (TODAY_ET - dt.timedelta(days=1)).isoformat()})
            if not isinstance(page, list) or not page: break
            js += page
        for ev in js:
            for m in ev.get("markets") or []:
                try:
                    outs = m.get("outcomes"); prices = m.get("outcomePrices")
                    outs = json.loads(outs) if isinstance(outs, str) else outs
                    prices = [float(p) for p in (json.loads(prices) if isinstance(prices, str) else prices or [])]
                    if not outs or len(outs) != 2 or len(prices) != 2: continue
                    if {o.lower() for o in outs} & {"yes", "no", "over", "under"}: continue
                    q = (m.get("question") or "") + " " + (m.get("sportsMarketType") or "")
                    if re.search(r"spread|o/u|total|1st|first half|half|quarter|period|inning|\(-|\(\+", q, re.I): continue
                    when = m.get("gameStartTime") or ev.get("startDate") or m.get("endDate")
                    date = et(when)[0] if when else None
                    g = pick_game(cands, date, [[o] for o in outs])
                    if not g: continue
                    rec = {"vol": int(float(m.get("volume") or 0)), "slug": ev.get("slug")}
                    if rec["vol"] <= 0: continue   # placeholder market with no trading yet
                    ba, bb = m.get("bestAsk"), m.get("bestBid")          # quoted for the first outcome
                    asks = [float(ba) if ba not in (None, "") else None, (1 - float(bb)) if bb not in (None, "") else None]
                    for i, (o, p) in enumerate(zip(outs, prices)):
                        side = side_of([o], g)
                        if not side: continue
                        rec[side] = p
                        if asks[i] is not None and 0 < asks[i] < 1: rec[side + "ask"] = round(asks[i], 3)
                    if "a" in rec and "h" in rec: out[f"{g['date']}|{g['a']}|{g['h']}"] = rec
                except Exception as e:
                    log(f"  poly skip: {e}")
        if out: break
    log(f"Polymarket {sport}: {len(out)} games matched")
    return out

# ---------------------------------------------------------------- line history for move alerts
def update_history(snaps):
    """snaps: {key: {sl, tot, hml, k, p}} for upcoming games. Keeps the first snapshot (opener) plus the last 71."""
    hist = load("history.json", {})
    t = int(NOW.timestamp() // 60)
    for key, s in snaps.items():
        row = [t, s.get("sl"), s.get("tot"), s.get("hml"), s.get("k"), s.get("p"), s.get("po")]
        if all(v is None for v in row[1:]): continue
        arr = hist.setdefault(key, [])
        if arr and arr[-1][1:] == row[1:]: continue        # unchanged since last snapshot
        arr.append(row)
        if len(arr) > 72: hist[key] = [arr[0]] + arr[-71:]
    cutoff = (TODAY_ET - dt.timedelta(days=2)).isoformat()
    hist = {k: v for k, v in hist.items() if k.split("|")[1] >= cutoff}
    save("history.json", hist)
    log(f"History: {len(hist)} games tracked")
    return hist


# ---------------------------------------------------------------- paper-trading test: system picks, graded after the game
FINALS = {}
STRAT_NAMES = {"gap": "Market gap", "steam": "Late line move", "angle": "Situational angles", "dog": "Underdog of the day"}
SPREAD_TH = {"nfl": 1.5, "cfb": 2.0, "nba": 2.0, "ncaab": 2.5}
TOTAL_TH = {"nfl": 2.0, "cfb": 3.0, "nba": 3.0, "ncaab": 3.0, "nhl": 0.5, "mlb": 0.5}
PRICE_TOTALS = {"nhl": 6.5, "mlb": 10.0}

TEST_END = "2026-12-31T23:59+00:00"   # keep tallying picks through year end; move this date to extend
# Late line move picks from before the 2-hour rule (Oct 21-28) that also pass it: the line moved 2+ points (or the
# price-adjusted total moved) in the 3 hours before the pick, and the pick was logged inside 2 hours of start.
# Checked against the saved line history on Oct 30. Every other old late-move pick is tagged "3h" and hidden in the app.
STEAM_2H_OLD = {"cfb|2026-10-23|ARMY|TLSA|spread", "cfb|2026-10-24|BAY|KU|spread", "cfb|2026-10-24|SDSU|CSU|spread",
                "nba|2026-10-26|MIN|CLE|spread", "mlb|2026-10-28|MIL|TB|total"}
STEAM_WINDOW_MIN = 120      # late line move: only log picks in the last 2 hours before start
BAD_PRICE_VOID = {"gap|ncaab|2026-11-11|FDU|ETAM"}   # FDU +650 paired with -520: books had FDU +390 to +430, so the edge never existed
STEAM_RETIRED = True        # Nov 11: late line move retired (16–23, −8u); its record now shows on the Lab tab
STEAM_LOOKBACK_MIN = 180    # ...and only count the move made over the last 3 hours (not since the line opened)

def _dec(a): return 1 + a / 100 if a > 0 else 1 + 100 / -a

def _conflicts(p, pool):
    """True if p bets against a pick already on the same game: the other team (spread/ML) or the other side of the total."""
    for q in pool:
        if q["key"] != p["key"]: continue
        if p["mkt"] == "total" and q["mkt"] == "total" and q["side"] != p["side"]: return True
        if p["mkt"] != "total" and q["mkt"] != "total" and q["side"] != p["side"]: return True
    return False
def _imp(a): return 1 / _dec(a)
def _book_line(mkt, side, line):
    """Consensus lines can sit between book numbers (72.75, -14.25). Use the nearest real number on the half-point grid,
    rounded against the pick so the record never gets a number no book offered: over 72.75 -> 73, under -> 72.5,
    -14.25 -> -14.5, +12.25 -> +12."""
    if line is None or mkt not in ("spread", "total") or abs(line * 2 - round(line * 2)) < 1e-9: return line
    lo, hi = math.floor(line * 2) / 2, math.ceil(line * 2) / 2
    if mkt == "total": return hi if side == "over" else lo
    return lo                                            # spread: the picked side's line, lower is worse for us
def _tag_agree(taken, p):
    """If p is the same bet as a standing pick on its game, tag the standing pick with p's strategy. True if tagged."""
    for q in taken:
        if q["mkt"] == p["mkt"] and q["side"] == p["side"]:
            if p["strat"] not in q.setdefault("agree", []): q["agree"].append(p["strat"])
            return True
    return False

def make_and_grade_picks(all_lines, MK, hist, B=None):
    P = load("picks.json", None)
    if not P:
        P = {"start": NOW.isoformat(timespec="minutes"), "end": (NOW + dt.timedelta(days=7)).isoformat(timespec="minutes"), "picks": []}
    if P.get("end", "") < TEST_END: P["end"] = TEST_END        # the test keeps running with the updated rules (first window ended Oct 28)
    for p in P["picks"]:                                   # which rule each late line move pick was made under
        if p["strat"] == "steam" and "rule" not in p:
            p["rule"] = "2h" if f"{p['key']}|{p['mkt']}" in STEAM_2H_OLD else "3h"
    have = {(p["strat"], p["key"], p["mkt"]) for p in P["picks"]}
    picked_games = {p["key"] for p in P["picks"]}
    mk = {f"{sp}|{r['date']}|{r['a']}|{r['h']}": r for sp, recs in MK.items() for r in recs}
    new = []
    now_h = NOW.isoformat(timespec="minutes")[:13]
    for sp, lines in all_lines.items():
        for k, o in (lines or {}).items():
            key = f"{sp}|{k}"
            if o.get("ts", "")[:13] != now_h or not o.get("start"): continue          # only lines seen pregame this hour
            mins = (dt.datetime.fromisoformat(o["start"].replace("Z", "+00:00")) - NOW).total_seconds() / 60
            if mins < 20: continue
            # Strategy 1, market gap: prediction market vs the sportsbook moneyline (12 hours or less to start)
            r = mk.get(key)
            if (mins <= 720 and r and o.get("hml") is not None and o.get("aml") is not None and ("gap", key, "ml") not in have
                    and 1.0 <= _imp(o["hml"]) + _imp(o["aml"]) <= 1.15):
                k_ = r.get("k") or {}
                kh = k_.get("h") or {}
                pm = ((kh.get("bid", 0) + kh.get("ask", 0)) / 2) if kh.get("bid") and kh.get("ask") else ((r.get("p") or {}).get("h"))
                if pm:
                    ph, pa = _imp(o["hml"]), _imp(o["aml"]); fh = ph / (ph + pa)
                    for side, prob, odds in (("home", pm, o["hml"]), ("away", 1 - pm, o["aml"])):
                        book_fair = fh if side == "home" else 1 - fh
                        ev = prob * _dec(odds) - 1
                        if prob - book_fair >= 0.03 and ev >= 0.02:
                            new.append({"strat": "gap", "key": key, "sport": sp, "mkt": "ml", "side": side, "odds": odds, "line": None,
                                        "fair": round(prob, 3), "edge": round(ev, 3), "start": o["start"], "at": NOW.isoformat(timespec="minutes")})
                            break
            # Strategy 2, late line move: a big move over the last 3 hours, logged in the last 2 hours before start,
            # one pick per game (spread or total, the bigger move). Moves made earlier in the day are old news by then.
            H = hist.get(key) or []
            if not STEAM_RETIRED and mins <= STEAM_WINDOW_MIN and len(H) >= 2 and not any(p["strat"] == "steam" and p["key"] == key for p in P["picks"] + new):
                ref_t = NOW.timestamp() / 60 - STEAM_LOOKBACK_MIN
                base = lambda ok: next((h for h in reversed(H) if ok(h) and h[0] <= ref_t), None) or next((h for h in H if ok(h)), None)
                cands = []
                fs = base(lambda h: h[1] is not None); ls = next((h for h in reversed(H) if h[1] is not None), None)
                th = SPREAD_TH.get(sp)
                if th and fs and ls and abs(ls[1] - fs[1]) >= th and ("steam", key, "spread") not in have:
                    side = "home" if ls[1] > fs[1] else "away"            # sl rising = money on home
                    line = -ls[1] if side == "home" else ls[1]
                    cands.append((abs(ls[1] - fs[1]) / th, {"strat": "steam", "rule": "2h", "key": key, "sport": sp, "mkt": "spread", "side": side, "odds": -110, "line": line,
                                "move": round(ls[1] - fs[1], 1), "start": o["start"], "at": NOW.isoformat(timespec="minutes")}))
                K = PRICE_TOTALS.get(sp)          # goals/runs per unit of Over probability: 5.5 at -140 is close to 6.5 at +120
                has = (lambda h: h[2] is not None and len(h) > 6 and h[6] is not None) if K else (lambda h: h[2] is not None)
                eff = (lambda h: h[2] + (h[6] - 0.5) * K) if K else (lambda h: h[2])
                ft = base(has); lt = next((h for h in reversed(H) if has(h)), None)
                tt = 0.4 if K else TOTAL_TH.get(sp)                  # hockey/baseball: about a 6-point shift in the Over's chance
                mv = eff(lt) - eff(ft) if ft and lt else 0
                if tt and ft and lt and abs(mv) >= tt and ("steam", key, "total") not in have:
                    side = "over" if mv > 0 else "under"
                    price = o.get("oo") if side == "over" else o.get("uo")
                    cands.append((abs(mv) / tt, {"strat": "steam", "rule": "2h", "key": key, "sport": sp, "mkt": "total", "side": side, "odds": price if price is not None else -110, "line": lt[2],
                                "move": round(mv, 1), "start": o["start"], "at": NOW.isoformat(timespec="minutes")}))
                for _, c in sorted(cands, key=lambda t: -t[0]):
                    if not _conflicts(c, P["picks"] + new):
                        new.append(c); break
    # cap: best 8 new market-gap picks per run so one noisy run can't flood the test
    gaps = sorted([p for p in new if p["strat"] == "gap"], key=lambda p: -p["edge"])[:8]
    new = gaps + [p for p in new if p["strat"] != "gap"]
    if B is not None:
        try: new += angle_picks(P, B, have, P["picks"] + new)
        except Exception: log(f"angle picks failed:\n{traceback.format_exc()}")
        try: new += dog_pick(P, B, MK, P["picks"] + new)
        except Exception: log(f"dog pick failed:\n{traceback.format_exc()}")
    # never bet both sides of a game: earlier picks stand, a later pick on the other side is dropped
    # one pick per game across strategies: a later pick from another strategy on a game already picked is dropped;
    # if it was the same bet (same market and side), the standing pick is tagged with that strategy in "agree"
    kept, blocked, dup = [], 0, 0
    for p in new:
        if _conflicts(p, P["picks"] + kept): blocked += 1; continue
        taken = [q for q in P["picks"] + kept if q["key"] == p["key"] and q["strat"] != p["strat"]]
        if taken:
            dup += 1
            if _tag_agree(taken, p): log(f"Test picks: {p['strat']} agreed with {taken[0]['strat']} on {p['key']} (tagged, not logged twice)")
            continue
        kept.append(p)
    new = kept
    if blocked: log(f"Test picks: {blocked} dropped for betting against an existing pick on the same game")
    if dup: log(f"Test picks: {dup} dropped, game already picked by another strategy")
    for p in new:
        t = injury_tag(p["sport"], p["key"])
        if t is not None: p["inj"] = t
    P["picks"].extend(new)
    # grade anything finished
    graded = 0
    for p in P["picks"]:
        if f"{p['strat']}|{p['key']}" in BAD_PRICE_VOID and p.get("result") != "void":
            p.update(result="void", units=0.0, note="voided: logged at a price pair no sportsbook offered (ESPN data mix-up)")
        if p.get("result") == "void": continue
        sp, k = p["sport"], p["key"].split("|", 1)[1]
        o = (all_lines.get(sp) or {}).get(k) or {}
        if p.get("result") is None and o:                              # last pregame number we saw = closing line
            if p["mkt"] == "ml": p["close"] = o.get("hml") if p["side"] == "home" else o.get("aml")
            elif p["mkt"] == "spread" and o.get("sl") is not None: p["close"] = -o["sl"] if p["side"] == "home" else o["sl"]
            elif p["mkt"] == "total": p["close"] = o.get("tot")
        f = final_score(B, p["key"])
        if not f: continue
        if p.get("result") is not None:                                # already graded: re-grade only if the final score was corrected
            if p.get("score") == f"{f[0]}-{f[1]}": continue
            log(f"  regrade {p['key']} {p['mkt']}: score {p.get('score')} -> {f[0]}-{f[1]}")
        a, h = f
        if p["mkt"] == "ml":
            m = h - a if p["side"] == "home" else a - h
            res = ("loss" if p["sport"] == "soccer" else "push") if m == 0 else "win" if m > 0 else "loss"   # soccer: a draw loses a win bet
        elif p["mkt"] == "spread":
            m = (h - a if p["side"] == "home" else a - h) + p["line"]
            res = "push" if m == 0 else "win" if m > 0 else "loss"
        else:
            s = a + h
            res = "push" if s == p["line"] else "win" if (s > p["line"]) == (p["side"] == "over") else "loss"
        p["result"], p["score"] = res, f"{a}-{h}"
        p["units"] = round(_dec(p["odds"]) - 1, 3) if res == "win" else -1.0 if res == "loss" else 0.0
        graded += 1
    grade_check(P)
    save("picks.json", P)
    log(f"Test picks: {len(new)} new, {graded} graded, {len(P['picks'])} total")
    return P



# ---------------------------------------------------------------- strategy 3: nightly top-5 situational angles
def _rows_as_dicts(sp, rows):
    out = []
    for r in rows or []:
        if sp == "nfl":
            season, _wk, date, time_, a, h, as_, hs, sl, tot, aml, hml, div, indoor, ar, hr, neu = r[:17]
        else:
            season, date, time_, a, h, as_, hs, sl, tot, aml, hml, div, indoor, ar, hr, neu = r[:16]
        out.append(dict(season=season, date=date, time=time_ or "19:00", a=a, h=h, as_=as_, hs=hs, sl=sl, tot=tot,
                        aml=aml, hml=hml, div=div, played=as_ is not None and hs is not None))
    return out

def _team_log(games, ab):
    asc = []
    for x in sorted((g for g in games if g["played"] and ab in (g["a"], g["h"])), key=lambda g: g["date"]):
        home = x["h"] == ab
        asc.append(dict(season=x["season"], date=x["date"], home=home, opp=x["a"] if home else x["h"],
                        pf=x["hs"] if home else x["as_"], pa=x["as_"] if home else x["hs"],
                        line=None if x["sl"] is None else (-x["sl"] if home else x["sl"]), tot=x["tot"], div=x["div"]))
    for i, x in enumerate(asc):
        p = asc[i - 1] if i else None
        x["prev"] = ("W" if p["pf"] > p["pa"] else "L" if p["pf"] < p["pa"] else "T") if p and p["season"] == x["season"] else None
    return list(reversed(asc))

ANGLE_SPORTS = {"nfl": "NFLV_ROWS", "cfb": "CFB_ROWS", "nba": "NBA_ROWS", "nhl": "NHL_ROWS", "mlb": "MLB_ROWS", "ncaab": "NCAAB_ROWS", "soccer": "SOCCER_ROWS"}
REAL_LINES = {"nfl", "cfb", "soccer"}

def angle_candidates(sp, games, g):
    real, cur = sp in REAL_LINES, max(x["season"] for x in games)
    minn = 6 if real else 10
    out = []
    for ab, is_home in ((g["a"], False), (g["h"], True)):
        log_ = _team_log(games, ab)
        if not log_: continue
        opp = g["h"] if ab == g["a"] else g["a"]
        recent = [x for x in log_ if x["season"] >= cur - 2]
        last = log_[0]
        prev = ("W" if last["pf"] > last["pa"] else "L" if last["pf"] < last["pa"] else "T") if last["season"] == cur else None
        line_now = None if g["sl"] is None else (-g["sl"] if is_home else g["sl"])
        splits = [("last 10", log_[:10]), ("this season", [x for x in log_ if x["season"] == cur]),
                  ("at home" if is_home else "on the road", [x for x in recent if x["home"] == is_home]),
                  (f"vs {opp}", [x for x in log_ if x["opp"] == opp])]
        if g["div"]: splits.append(("conference games" if sp == "cfb" else "division games", [x for x in recent if x["div"]]))
        if prev in ("W", "L"): splits.append(("after a win" if prev == "W" else "after a loss", [x for x in recent if x["prev"] == prev]))
        if real and line_now not in (None, 0):
            fav = line_now < 0
            splits.append(("as a favorite" if fav else "as an underdog", [x for x in recent if x["line"] is not None and ((x["line"] < 0) if fav else (x["line"] > 0))]))
        for label, arr in splits:
            if real:
                ats = [x for x in arr if x["line"] is not None and x["pf"] - x["pa"] + x["line"] != 0]
                if len(ats) >= minn and line_now is not None:
                    w = sum(1 for x in ats if x["pf"] - x["pa"] + x["line"] > 0); p = w / len(ats)
                    if p >= .7 or p <= .3:
                        side = ("home" if is_home else "away") if p >= .5 else ("away" if is_home else "home")
                        out.append(dict(score=abs(p - .5) * len(ats) ** .5, mkt="spread", side=side,
                                        line=(-g["sl"] if side == "home" else g["sl"]), odds=-110,
                                        why=f"{ab} {w}–{len(ats)-w} against the spread, {label}" + ("" if p >= .5 else " (fading them)")))
                ous = [x for x in arr if x["tot"] is not None and x["pf"] + x["pa"] != x["tot"]]
                if len(ous) >= minn and g["tot"] is not None:
                    o = sum(1 for x in ous if x["pf"] + x["pa"] > x["tot"]); p = o / len(ous)
                    if p >= .7 or p <= .3:
                        out.append(dict(score=abs(p - .5) * len(ous) ** .5, mkt="total", side="over" if p >= .5 else "under",
                                        line=g["tot"], odds=-110,
                                        why=f"{ab} games {'over' if p >= .5 else 'under'} the closing total {o if p >= .5 else len(ous)-o} of {len(ous)}, {label}"))
            su = [x for x in arr if x["pf"] != x["pa"]]
            if len(su) >= minn and g["hml"] is not None and g["aml"] is not None:
                w = sum(1 for x in su if x["pf"] > x["pa"]); p = w / len(su)
                if p >= .75 or p <= .25:
                    side = ("home" if is_home else "away") if p >= .5 else ("away" if is_home else "home")
                    odds = g["hml"] if side == "home" else g["aml"]
                    if sp == "nhl":                                # hockey: records are already in the price, so demand value
                        ph, pa = _imp(g["hml"]), _imp(g["aml"])
                        book = (ph if side == "home" else pa) / (ph + pa)
                        rec = 0.5 + ((p if p >= .5 else 1 - p) - 0.5) * len(su) / (len(su) + 20)   # shrink small samples toward 50%
                        if not (-150 <= odds <= 150) or rec - book < 0.03: continue
                    if -200 <= odds <= 200:                       # skip heavy chalk, where a great record is already priced in
                        out.append(dict(score=abs(p - .5) * len(su) ** .5 * 0.7, mkt="ml", side=side, line=None, odds=odds,
                                        why=f"{ab} {w}–{len(su)-w} straight up, {label}" + ("" if p >= .5 else " (fading them)")))
    return out

def angle_picks(P, B, have, exposure=()):
    today = TODAY_ET.isoformat()
    already = [p for p in P["picks"] if p["strat"] == "angle" and p["key"].split("|")[1] == today]
    need = 5 - len(already)
    if need <= 0: return []
    taken = {p["key"] for p in already}
    pool = []
    for sp, rk in ANGLE_SPORTS.items():
        games = _rows_as_dicts(sp, B.get(rk))
        if not games: continue
        for g in games:
            if g["played"] or g["date"] != today: continue
            start = dt.datetime.fromisoformat(f"{g['date']}T{g['time']}:00").replace(tzinfo=ET)
            mins = (start - NOW).total_seconds() / 60
            if mins < 20: continue
            key = f"{sp}|{g['date']}|{g['a']}|{g['h']}"
            if key in taken: continue
            for c in angle_candidates(sp, games, g):
                pool.append((c["score"], key, sp, start, c))
    pool.sort(key=lambda t: -t[0])
    new, used = [], set()
    others = {}                                    # games already picked by another strategy: skip them (tag if same bet) so the slot goes to the next game
    for q in exposure:
        if q["strat"] != "angle": others.setdefault(q["key"], []).append(q)
    for score, key, sp, start, c in pool:
        if key in used or ("angle", key, c["mkt"]) in have: continue
        if key in others:
            used.add(key)                          # only the game's best angle counts for the tag
            _tag_agree(others[key], {"strat": "angle", "mkt": c["mkt"], "side": c["side"]}); continue
        if _conflicts({"key": key, "mkt": c["mkt"], "side": c["side"]}, list(exposure) + new): continue
        used.add(key)
        new.append({"strat": "angle", "key": key, "sport": sp, "mkt": c["mkt"], "side": c["side"], "odds": c["odds"], "line": _book_line(c["mkt"], c["side"], c["line"]),
                    "why": c["why"], "rank": round(score, 2), "start": start.astimezone(dt.timezone.utc).isoformat(timespec="minutes"),
                    "at": NOW.isoformat(timespec="minutes")})
        if len(new) >= need: break
    return new

# ---------------------------------------------------------------- strategy 4: one underdog of the day
def dog_pick(P, B, MK, pool=()):
    today = TODAY_ET.isoformat()
    if any(p["strat"] == "dog" and p["key"].split("|")[1] == today for p in P["picks"]): return []
    if NOW.astimezone(ET).hour < 10: return []          # wait for the day's lines to settle
    mk = {f"{sp}|{r['date']}|{r['a']}|{r['h']}": r for sp, recs in MK.items() for r in recs}
    best = best_all = None                     # best_all ignores the one-pick-per-game rule, to tag agreement
    taken_keys = {q["key"] for q in pool}
    for sp, rk in ANGLE_SPORTS.items():
        games = _rows_as_dicts(sp, B.get(rk))
        if not games: continue
        dml_idx = {}
        if sp == "soccer":
            for r in B.get(rk) or []:
                if len(r) > 18: dml_idx[(r[1], r[3], r[4])] = r[18]
        for g in games:
            if g["played"] or g["date"] != today or g["hml"] is None or g["aml"] is None: continue
            start = dt.datetime.fromisoformat(f"{g['date']}T{g['time']}:00").replace(tzinfo=ET)
            if (start - NOW).total_seconds() < 1200: continue
            key = f"{sp}|{g['date']}|{g['a']}|{g['h']}"
            imps = [_imp(g["hml"]), _imp(g["aml"])]
            d = dml_idx.get((g["date"], g["a"], g["h"]))
            if d is not None: imps.append(_imp(d))
            tot = sum(imps)
            if not (1.0 <= tot <= 1.15): continue          # not a real two-sided price
            r = mk.get(key) or {}
            cands = angle_candidates(sp, games, g)
            for side, odds in (("home", g["hml"]), ("away", g["aml"])):
                if odds is None or not (100 <= odds <= 250): continue
                if _conflicts({"key": key, "mkt": "ml", "side": side}, pool): continue
                book_fair = _imp(odds) / tot
                k = (r.get("k") or {}).get("h" if side == "home" else "a") or {}
                kmid = (k["bid"] + k["ask"]) / 2 if k.get("bid") and k.get("ask") else None
                pp = (r.get("p") or {}).get("h" if side == "home" else "a") if (r.get("p") or {}).get("vol", 0) > 0 else None
                market = kmid if kmid is not None else pp
                ev = market * _dec(odds) - 1 if market is not None else None
                support = [c for c in cands if c["side"] == side and c["mkt"] in ("ml", "spread")]
                ang = max((c["score"] for c in support), default=0)
                ev_book = book_fair * _dec(odds) - 1             # value against the no-vig sportsbook price (about zero, minus the vig)
                if not ((ev is not None and ev > 0) or support): continue   # no market edge and no trend: not a pick
                score = (ev if ev is not None else ev_book) * 100 + ang * 3
                why = []
                if ev is not None and ev > 0: why.append(f"{'Kalshi' if kmid is not None else 'Polymarket'} prices them at {market*100:.0f}%, the book’s odds imply {_imp(odds)*100:.0f}% ({ev*100:+.1f}% value)")
                if support: why.append(max(support, key=lambda c: c["score"])["why"])
                if not why: why.append(f"Best price among today’s underdogs; no strong market or trend signal behind it")
                cand = (score, {"strat": "dog", "key": key, "sport": sp, "mkt": "ml", "side": side, "odds": odds, "line": None,
                                    "why": "; ".join(why), "rank": round(score, 2),
                                    "start": start.astimezone(dt.timezone.utc).isoformat(timespec="minutes"), "at": NOW.isoformat(timespec="minutes")})
                if best_all is None or score > best_all[0]: best_all = cand
                if key not in taken_keys and (best is None or score > best[0]): best = cand
    if best_all and best_all[1]["key"] in taken_keys:                      # the top underdog was already picked: tag it
        p = best_all[1]
        if _tag_agree([q for q in pool if q["key"] == p["key"]], p): log(f"Underdog of the day agreed with an existing pick on {p['key']} (tagged); next-best underdog used")
    return [best[1]] if best else []

# ---------------------------------------------------------------- Lab: side tests, kept out of the main record (data/lab_picks.json)
# Sharp money follow (stale price): right after each Odds API lines pull, bet where a price Derek can take (Hard Rock FL or
# Kalshi) beats Pinnacle's no-vig fair price by 3%+. One pick per game; never both sides; 20 min to 12 h before start.
LAB_SPORTS = ("nfl", "nhl", "nba", "cfb", "ncaab")
STALE_MIN_EV, STALE_MAX_EV = 0.03, 0.15
def _pin_fair(bms, mkey, point=None):
    """Pinnacle no-vig fair probability per outcome name for one market (spreads/totals: at this point)."""
    pin = next((b for b in bms if b["key"] == "pinnacle"), None)
    m = next((m for m in (pin or {}).get("markets") or [] if m["key"] == mkey), None)
    if not m or len(m["outcomes"]) != 2: return None
    o = m["outcomes"]
    if mkey != "h2h" and (point is None or any(abs(abs(x.get("point", 0)) - abs(point)) > 1e-9 for x in o)): return None
    a, b = _imp(o[0]["price"]), _imp(o[1]["price"])
    return {o[0]["name"]: a / (a + b), o[1]["name"]: b / (a + b)}
def _kalshi_odds(ask):
    """American odds that match buying a Kalshi YES at this ask, after Kalshi's trading fee (about 7% x p x (1-p))."""
    cost = ask + 0.07 * ask * (1 - ask)
    d = 1 / cost
    return round((d - 1) * 100) if d >= 2 else round(-100 / (d - 1))

LAB_ANGLE_FROM = "2026-12-16"; ANGLE_LOW, ANGLE_TOP = 1.39, 1.75
BOUNCE_LOSS = 28
def cfb_bounce(B, existing):
    games = _rows_as_dicts("cfb", B.get("CFB_ROWS"))
    last, out, today = {}, [], TODAY_ET.isoformat()
    taken = {p["key"] for p in existing if p["strat"] == "bounce"}
    for g in sorted(games, key=lambda g: g["date"]):
        if g["played"]:
            last[g["a"]] = (g["season"], g["as_"] - g["hs"]); last[g["h"]] = (g["season"], g["hs"] - g["as_"]); continue
        if g["date"] != today or g["sl"] is None: continue
        key = f"cfb|{g['date']}|{g['a']}|{g['h']}"
        start = dt.datetime.fromisoformat(f"{g['date']}T{g['time']}:00").replace(tzinfo=ET)
        if key in taken or (start - NOW).total_seconds() < 1200: continue
        hit = [side for team, side in ((g["a"], "away"), (g["h"], "home"))
               if last.get(team) and last[team][0] == g["season"] and last[team][1] <= -BOUNCE_LOSS]
        if len(hit) != 1: continue                       # both teams got blown out: no pick
        side = hit[0]; team = g["a"] if side == "away" else g["h"]
        out.append({"strat": "bounce", "key": key, "sport": "cfb", "mkt": "spread", "side": side, "odds": -110,
                    "line": _book_line("spread", side, -g["sl"] if side == "home" else g["sl"]),
                    "why": f"{team} lost its last game by {-last[team][1]}", "start": start.astimezone(dt.timezone.utc).isoformat(timespec="minutes"),
                    "at": NOW.isoformat(timespec="minutes")})
    return out

# NFL totals grade (Lab test from Dec 16): 11-factor model, weights fit on 2021-2025 by ridge regression and frozen.
# Backtest on unseen seasons: A+B grades 91-66 (58.0%), +16.7u. Bet the over/under when the model's edge is 2%+ (B) or 4%+ (A), 1u flat.
NFLT_W = {"names": ["pace_vs_total", "pace_last5_vs_total", "season_ou", "form_last5_ou", "total_size", "spread_size", "rest_sum",
                    "division_game", "neutral", "late_season", "indoor"],
          "mu": [0.433822, 0.469585, -0.298375, 0.117366, 0.077999, 0.751708, 1.651214, 0.353201, 0.019132, 0.510072, 0.316409],
          "sd": [3.799338, 4.466752, 7.695048, 9.287218, 0.617261, 0.497584, 4.496477, 0.477964, 0.136988, 0.303262, 0.465075],
          "b": [-0.764844, -0.078304, -0.110209, 0.37894, -0.491428, 0.574971, -0.64196, -0.239717, -0.239383, 0.396263, 0.355826],
          "ym": 0.139073, "sig": 13.0694}
def _ncdf(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))
def nfl_total_preds(rows):
    """Model lean in points (+ = over) for every NFL game with a total, using only games finished before its date."""
    G = []
    for r in rows or []:
        s, _wk, d, t, a, h, as_, hs, sl, tot, aml, hml, div, ind, ar, hr, neu = r[:17]
        G.append(dict(s=s, d=d, t=t or "13:00", a=a, h=h, as_=as_, hs=hs, sl=sl, tot=tot, div=div or 0, ind=ind or 0, neu=neu or 0))
    G.sort(key=lambda g: (g["d"], g["h"]))
    span = {}
    for g in G:
        lo, hi = span.get(g["s"], (g["d"], g["d"])); span[g["s"]] = (min(lo, g["d"]), max(hi, g["d"]))
    hist, out, i = {}, {}, 0
    W = NFLT_W
    while i < len(G):
        d = G[i]["d"]; j = i
        while j < len(G) and G[j]["d"] == d: j += 1
        for g in G[i:j]:
            if g["tot"] is None: continue
            s = g["s"]; tot = g["tot"]
            hh = [x for x in hist.get(g["h"], []) if x["s"] == s]; ha = [x for x in hist.get(g["a"], []) if x["s"] == s]
            def m(L, k, n=None):
                L = L[-n:] if n else L
                return sum(x[k] for x in L) / len(L) if L else 0.0
            def pace(L, n=None): return m(L, "pts", n) if L else None
            def rest(L): return min(14, (dt.date.fromisoformat(d) - dt.date.fromisoformat(L[-1]["d"])).days) if L else 14
            ph, pa = pace(hh), pace(ha)
            a0, a1 = span[s]
            stage = (dt.date.fromisoformat(d) - dt.date.fromisoformat(a0)).days / max(1, (dt.date.fromisoformat(a1) - dt.date.fromisoformat(a0)).days)
            f = [((ph if ph is not None else tot) + (pa if pa is not None else tot)) / 2 - tot,
                 ((pace(hh, 5) or tot) + (pace(ha, 5) or tot)) / 2 - tot,
                 m(hh, "ou") + m(ha, "ou"), m(hh, "ou", 5) + m(ha, "ou", 5),
                 (tot - 44) / 7, abs(g["sl"] or 0) / 7, rest(hh) + rest(ha) - 14,
                 g["div"], g["neu"], stage, g["ind"]]
            out[f"nfl|{d}|{g['a']}|{g['h']}"] = (W["ym"] + sum(b * (x - mu) / sd for x, mu, sd, b in zip(f, W["mu"], W["sd"], W["b"])), g)
        for g in G[i:j]:
            if g["hs"] is None or g["as_"] is None: continue
            pts = g["hs"] + g["as_"]; ou = pts - g["tot"] if g["tot"] is not None else 0
            for team in (g["a"], g["h"]): hist.setdefault(team, []).append(dict(s=g["s"], d=d, pts=pts, ou=ou))
        i = j
    return out
def nfl_total_grade(B, existing):
    """Game-day picks: B grade = edge 2-4% over the 52.4% needed at -110, A = 4%+."""
    out, today = [], TODAY_ET.isoformat()
    taken = {p["key"] for p in existing if p["strat"] == "nfl_total"}
    for key, (pred, g) in nfl_total_preds(B.get("NFLV_ROWS")).items():
        if g["d"] != today or g["hs"] is not None or key in taken: continue
        start = dt.datetime.fromisoformat(f"{g['d']}T{g['t']}:00").replace(tzinfo=ET)
        if (start - NOW).total_seconds() < 1200: continue
        edge = math.floor((_ncdf(abs(pred) / NFLT_W["sig"]) - 0.5238) * 1000) / 1000     # rounded down so the grade matches the shown edge
        if edge < 0.02: continue
        side = "over" if pred > 0 else "under"
        out.append({"strat": "nfl_total", "key": key, "sport": "nfl", "mkt": "total", "side": side, "odds": -110,
                    "line": _book_line("total", side, g["tot"]), "grade": "A" if edge >= 0.04 else "B", "edge": round(edge, 3),
                    "why": f"Model leans {side} by {abs(pred):.1f} pts",
                    "start": start.astimezone(dt.timezone.utc).isoformat(timespec="minutes"), "at": NOW.isoformat(timespec="minutes")})
    return out

def lab_run(MK, sched):
    L = load("lab_picks.json", None) or {"start": NOW.isoformat(timespec="minutes"), "picks": []}
    picks = L["picks"]
    meta = load("odds_meta.json", {})
    fresh = meta.get("last") and (NOW - dt.datetime.fromisoformat(meta["last"])).total_seconds() <= 40 * 60
    allodds = load("odds.json", {}) or {}
    new = []
    if fresh:
        mk = {f"{sp}|{r['date']}|{r['a']}|{r['h']}": r for sp, recs in MK.items() for r in recs}
        for sp in LAB_SPORTS:
            games, names = sched.get(sp, ([], {}))
            cands = candidates(sp, games, names)
            for e in allodds.get(sp) or []:
                st = dt.datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
                mins = (st - NOW).total_seconds() / 60
                g = pick_game(cands, st.astimezone(ET).date().isoformat(), [[e["away_team"]], [e["home_team"]]])
                if not g: continue
                key = f"{sp}|{g['date']}|{g['a']}|{g['h']}"
                flip = side_of([e["away_team"]], g) == "h"            # neutral site listed the other way round
                name_of = {"away": e["home_team"] if flip else e["away_team"], "home": e["away_team"] if flip else e["home_team"]}
                bms = e.get("bookmakers") or []
                # closing value for open picks on this game: Pinnacle's fair price now (the last pull before start is the close)
                for p in picks:
                    if p["key"] == key and p.get("result") is None and mins > 0:
                        f = _pin_fair(bms, {"ml": "h2h", "spread": "spreads", "total": "totals"}[p["mkt"]], p.get("line"))
                        nm = name_of[p["side"]] if p["mkt"] != "total" else p["side"].capitalize()
                        if f and nm in f:
                            p["close_fair"] = round(f[nm], 3); p["clv"] = round(f[nm] * _dec(p["odds"]) - 1, 3)
                if not (20 <= mins <= 720) or any(p["key"] == key for p in picks + new): continue
                opts = []
                fh = _pin_fair(bms, "h2h")
                # Kalshi moneyline
                k = (mk.get(key) or {}).get("k") or {}
                if fh:
                    for side in ("away", "home"):
                        q = k.get(side[0]) or {}
                        ask, bid = q.get("ask"), q.get("bid")
                        if not ask or not bid or ask - bid > 0.04 or not (0.1 <= ask <= 0.9) or (k.get("vol") or 0) < 1000: continue
                        fair = fh.get(name_of[side]); odds = _kalshi_odds(ask)
                        if fair is None: continue
                        opts.append(dict(outlet="Kalshi", mkt="ml", side=side, line=None, odds=odds, fair=fair, ask=ask))
                # Hard Rock FL: moneyline, and spreads/totals at the same number Pinnacle has
                hr = next((b for b in bms if b["key"] == "hardrockbet_fl"), None)
                for m in (hr or {}).get("markets") or []:
                    for o in m["outcomes"]:
                        if m["key"] == "h2h":
                            f = fh; side = "home" if o["name"] == name_of["home"] else "away"; line = None
                        else:
                            f = _pin_fair(bms, m["key"], o.get("point"))
                            side = (o["name"].lower() if m["key"] == "totals" else ("home" if o["name"] == name_of["home"] else "away"))
                            line = o.get("point")
                        if not f or o["name"] not in f: continue
                        opts.append(dict(outlet="HR", mkt={"h2h": "ml", "spreads": "spread", "totals": "total"}[m["key"]], side=side,
                                         line=line, odds=o["price"], fair=f[o["name"]]))
                best = None
                for x in opts:
                    if not (-300 <= x["odds"] <= 300): continue
                    ev = x["fair"] * _dec(x["odds"]) - 1
                    if STALE_MIN_EV <= ev <= STALE_MAX_EV and (best is None or ev > best[0]): best = (ev, x)
                if best:
                    ev, x = best
                    new.append({"strat": "stale", "key": key, "sport": sp, "mkt": x["mkt"], "side": x["side"], "line": x["line"],
                                "odds": x["odds"], "outlet": x["outlet"], **({"ask": x["ask"]} if "ask" in x else {}),
                                "fair": round(x["fair"], 3), "edge": round(ev, 3), "start": e["commence_time"].replace("Z", "+00:00")[:16] + "+00:00",
                                "at": NOW.isoformat(timespec="minutes")})
    # Lab tests added Dec 16 (rules fixed from the Oct 21-Dec 15 data; tested from here on):
    # Top-rank angles: main angle picks with rank 1.75+ (the top third so far), 1 unit.
    # Rank-sized angles: every main angle pick, 0.5u below rank 1.39, 1u to 1.75, 2u at 1.75+.
    have = {(p["strat"], p["key"], p["mkt"]) for p in picks + new}
    for q in (load("picks.json", None) or {}).get("picks", []):
        if q["strat"] != "angle" or q.get("rank") is None or q.get("result") is not None or q["at"] < LAB_ANGLE_FROM: continue
        base = {k: q[k] for k in ("key", "sport", "mkt", "side", "odds", "line", "why", "rank", "start", "at") if k in q}
        if q["rank"] >= ANGLE_TOP and ("angle_top", q["key"], q["mkt"]) not in have:
            new.append(dict(base, strat="angle_top", stake=1.0))
        if ("angle_sized", q["key"], q["mkt"]) not in have:
            new.append(dict(base, strat="angle_sized", stake=0.5 if q["rank"] < ANGLE_LOW else 1.0 if q["rank"] < ANGLE_TOP else 2.0))
    # College football bounce-back: a team that lost its last game this season by 28+ points, against the spread.
    if LAB_B.get("B") is not None:
        try: new += cfb_bounce(LAB_B["B"], picks + new)
        except Exception: log(f"lab bounce-back failed:\n{traceback.format_exc()}")
        try: new += nfl_total_grade(LAB_B["B"], picks + new)
        except Exception: log(f"lab NFL totals grade failed:\n{traceback.format_exc()}")
    for p in new:
        t = injury_tag(p["sport"], p["key"])
        if t is not None: p["inj"] = t
    picks.extend(new)
    graded = 0
    for p in picks:
        if p.get("result") is not None: continue
        f = final_score(None, p["key"])
        if not f: continue
        a, h = f
        if p["mkt"] == "ml":
            mg = h - a if p["side"] == "home" else a - h
            res = ("loss" if p["sport"] == "soccer" else "push") if mg == 0 else "win" if mg > 0 else "loss"   # soccer: a draw loses a win bet
        elif p["mkt"] == "spread":
            mg = (h - a if p["side"] == "home" else a - h) + p["line"]; res = "push" if mg == 0 else "win" if mg > 0 else "loss"
        else:
            t = a + h; res = "push" if t == p["line"] else "win" if (t > p["line"]) == (p["side"] == "over") else "loss"
        p["result"], p["score"] = res, f"{a}-{h}"
        p["units"] = round((_dec(p["odds"]) - 1) * p.get("stake", 1.0), 3) if res == "win" else -p.get("stake", 1.0) if res == "loss" else 0.0
        graded += 1
    save("lab_picks.json", L)
    log(f"Lab: {len(new)} new picks ({', '.join(sorted(set(p['strat'] for p in new))) or 'none'}), stale-price{'' if fresh else ' (no fresh Pinnacle pull this run)'}, {graded} graded, {len(picks)} total")
    return L

def final_score(B, key):
    """[away, home] final for a pick key. Falls back to the same game listed with home/away swapped
    (neutral-site games: ESPN sometimes flips which team is 'home' after the pick is logged)."""
    B = B if B is not None else LAB_B.get("B")
    f = FINALS.get(key) or (rows_final(B, key) if B is not None else None)
    if f: return f
    sp, date, a, h = key.split("|")
    sw = f"{sp}|{date}|{h}|{a}"
    f = FINALS.get(sw) or (rows_final(B, sw) if B is not None else None)
    return [f[1], f[0]] if f else None

LAB_B = {}                                            # the run's bundle, so Lab grading can read final scores
GRADE_CHECK_HOUR = 8                                  # ET: daily morning check that yesterday's picks all graded
def grade_check(P):
    """Every run: list picks still ungraded 6+ hours after start (shown on the Bets tab).
    Once a day after 8 AM ET: log them and raise a warning on the GitHub run."""
    cut = NOW - dt.timedelta(hours=6)
    miss = [p for p in P["picks"] if p.get("result") is None and p.get("start")
            and dt.datetime.fromisoformat(p["start"].replace("Z", "+00:00")) <= cut]
    gc = P.setdefault("grade_check", {})
    gc["missing"] = [{k: p.get(k) for k in ("key", "strat", "mkt", "side", "start")} for p in miss]
    gc["at"] = NOW.isoformat(timespec="minutes")
    today = TODAY_ET.isoformat()
    if NOW.astimezone(ET).hour >= GRADE_CHECK_HOUR and gc.get("day") != today:
        gc["day"] = today
        if miss:
            log(f"Grade check: {len(miss)} pick(s) not graded 6+ h after start: " + ", ".join(f"{p['key']} {p['mkt']}" for p in miss))
            print(f"::warning::Grade check: {len(miss)} pick(s) still ungraded: " + ", ".join(p["key"] for p in miss), flush=True)
        else:
            log("Grade check: every finished pick is graded")

def rows_final(B, key):
    sp, date, a, h = key.split("|")
    for g in _rows_as_dicts(sp, B.get(ANGLE_SPORTS.get(sp, ""), [])):
        if g["played"] and g["a"] == a and g["h"] == h and g["date"] == date: return [g["as_"], g["hs"]]
    return None


# ---------------------------------------------------------------- college basketball (sportsdataverse ESPN archive)
def build_ncaab():
    cur = season_year(8) + 1                      # file year = season end year
    games, names, conf, confname = [], {}, {}, {}
    for y in (cur - 2, cur - 1, cur):
        d = parquet(f"{SDV}/espn_mens_college_basketball_schedules/mbb_schedule_{y}.parquet")
        if d is None: continue
        d = d[d.season_type.isin([2, 3])]
        for _, r in d.iterrows():
            a, h = r.away_abbreviation, r.home_abbreviation
            if not a or not h: continue
            names[a] = r.away_short_display_name or r.away_location or a
            names[h] = r.home_short_display_name or r.home_location or h
            for ab, cid in ((a, r.away_conference_id), (h, r.home_conference_id)):
                if nz(cid) is not None: conf[ab] = str(int(cid))
            if bool(r.conference_competition) and nz(r.groups_short_name) and nz(r.home_conference_id) is not None:
                confname[str(int(r.home_conference_id))] = r.groups_short_name
            date, time_ = et(r.start_date)
            done = bool(r.status_type_completed)
            rk = lambda v: int(v) if nz(v) is not None and 0 < int(v) <= 25 else None
            games.append(dict(season=int(y), date=date, time=time_, a=a, h=h, **{"as": int(r.away_score) if done else None},
                              hs=int(r.home_score) if done else None, div=1 if r.conference_competition else 0,
                              neutral=1 if r.neutral_site else 0, ark=rk(r.away_current_rank), hrk=rk(r.home_current_rank)))
    conf_named = {ab: confname.get(c, "Conference") for ab, c in conf.items()}
    log(f"NCAAB: {len(games)} games")
    return add_rest(games), names, conf_named

# ---------------------------------------------------------------- soccer (football-data.co.uk: results + Pinnacle closing odds)
SOCCER_LEAGUES = {"E0": "Premier League", "SP1": "La Liga", "I1": "Serie A", "D1": "Bundesliga", "F1": "Ligue 1"}
LONDON = ZoneInfo("Europe/London")

def _am(decv):
    try:
        d = float(decv)
        if not d or d <= 1.0 or math.isnan(d): return None
        return int(round((d - 1) * 100)) if d >= 2 else -int(round(100 / (d - 1)))
    except Exception: return None

def _first(row, *cols):
    for c in cols:
        if c in row and nz(row[c]) is not None and str(row[c]).strip() != "": return row[c]
    return None

def _soccer_dt(date_s, time_s):
    date_s = str(date_s).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            d = dt.datetime.strptime(date_s, fmt); break
        except Exception: d = None
    if d is None: return None, None
    hh, mm = (str(time_s).strip() or "15:00").split(":")[:2] if time_s and ":" in str(time_s) else ("15", "00")
    local = d.replace(hour=int(hh), minute=int(mm), tzinfo=LONDON).astimezone(ET)
    return local.strftime("%Y-%m-%d"), local.strftime("%H:%M")

def _soccer_row(r, season, upcoming):
    date, time_ = _soccer_dt(r.get("Date"), r.get("Time"))
    if not date or not r.get("HomeTeam") or not r.get("AwayTeam"): return None
    if upcoming:
        h, d_, a = _first(r, "PSH", "AvgH", "B365H"), _first(r, "PSD", "AvgD", "B365D"), _first(r, "PSA", "AvgA", "B365A")
        ou = _first(r, "P>2.5", "Avg>2.5", "B365>2.5"); ah = _first(r, "AHh")
    else:
        h, d_, a = _first(r, "PSCH", "AvgCH", "B365CH", "PSH"), _first(r, "PSCD", "AvgCD", "B365CD", "PSD"), _first(r, "PSCA", "AvgCA", "B365CA", "PSA")
        ou = _first(r, "PC>2.5", "AvgC>2.5", "B365C>2.5", "P>2.5"); ah = _first(r, "AHCh", "AHh")
    done = not upcoming and nz(r.get("FTHG")) is not None and nz(r.get("FTAG")) is not None
    try: ahv = float(ah) if ah is not None else None
    except Exception: ahv = None
    return dict(season=season, date=date, time=time_, a=str(r["AwayTeam"]).strip(), h=str(r["HomeTeam"]).strip(),
                **{"as": int(float(r["FTAG"])) if done else None}, hs=int(float(r["FTHG"])) if done else None,
                sl=(-ahv if ahv is not None else None), tot=2.5 if ou is not None else None,
                aml=_am(a), hml=_am(h), dml=_am(d_), div=0, lg=r.get("Div"))

def build_soccer():
    y = season_year(7)
    games = []
    for yy in (y - 2, y - 1, y):
        code = f"{yy % 100:02d}{(yy + 1) % 100:02d}"
        for div in SOCCER_LEAGUES:
            rr = get(f"https://www.football-data.co.uk/mmz4281/{code}/{div}.csv", timeout=40)
            if rr is None: continue
            try: df = pd.read_csv(io.StringIO(rr.content.decode("latin-1")))
            except Exception as e: log(f"  soccer {div} {code}: {e}"); continue
            for rec in df.to_dict("records"):
                rec["Div"] = rec.get("Div") or div
                g = _soccer_row(rec, yy, False)
                if g and g["hs"] is not None: games.append(g)
    fx = get("https://www.football-data.co.uk/fixtures.csv", timeout=40)
    n_up = 0
    if fx is not None:
        try:
            df = pd.read_csv(io.StringIO(fx.content.decode("utf-8-sig", errors="replace")))
            for rec in df.to_dict("records"):
                if rec.get("Div") not in SOCCER_LEAGUES: continue
                g = _soccer_row(rec, y, True)
                if g: games.append(g); n_up += 1
        except Exception as e: log(f"  soccer fixtures: {e}")
    try: n_up += soccer_upcoming_espn(games)
    except Exception as e: log(f"  soccer ESPN fixtures: {e}")
    seen, out = set(), []
    for g in games:
        k = (g["date"], g["a"], g["h"])
        if k in seen: continue
        seen.add(k); out.append(g)
    log(f"Soccer: {len(out)} matches ({n_up} upcoming)")
    return add_rest(out)


ESPN_SOCCER = {"E0": "eng.1", "SP1": "esp.1", "I1": "ita.1", "D1": "ger.1", "F1": "fra.1"}
SOCCER_ALIAS = {"manchester united": "Man United", "manchester city": "Man City", "nottingham forest": "Nott'm Forest",
    "wolverhampton wanderers": "Wolves", "tottenham hotspur": "Tottenham", "brighton and hove albion": "Brighton", "brighton hove albion": "Brighton",
    "west ham united": "West Ham", "newcastle united": "Newcastle", "leeds united": "Leeds", "afc bournemouth": "Bournemouth",
    "atletico madrid": "Ath Madrid", "athletic club": "Ath Bilbao", "real sociedad": "Sociedad", "celta vigo": "Celta",
    "rayo vallecano": "Vallecano", "real betis": "Betis", "deportivo alaves": "Alaves", "espanyol": "Espanol",
    "borussia dortmund": "Dortmund", "bayer leverkusen": "Leverkusen", "borussia monchengladbach": "M'gladbach",
    "eintracht frankfurt": "Ein Frankfurt", "fc cologne": "FC Koln", "1 fc koln": "FC Koln", "vfb stuttgart": "Stuttgart",
    "tsg hoffenheim": "Hoffenheim", "sc freiburg": "Freiburg", "fsv mainz 05": "Mainz", "mainz": "Mainz", "werder bremen": "Werder Bremen",
    "paris saintgermain": "Paris SG", "paris saint germain": "Paris SG", "olympique marseille": "Marseille", "olympique lyonnais": "Lyon",
    "as monaco": "Monaco", "stade rennais": "Rennes", "internazionale": "Inter", "inter milan": "Inter", "ac milan": "Milan",
    "as roma": "Roma", "hellas verona": "Verona"}

def _team_match(name, known):
    import difflib
    n = norm(name)
    if n in SOCCER_ALIAS and SOCCER_ALIAS[n] in known: return SOCCER_ALIAS[n]
    by_norm = {norm(k): k for k in known}
    if n in by_norm: return by_norm[n]
    strip = lambda x: " ".join(w for w in x.split() if w not in ("fc", "cf", "afc", "ac", "as", "sc", "club", "de", "the", "calcio"))
    cand = {strip(k): v for k, v in by_norm.items()}
    m = difflib.get_close_matches(strip(n), list(cand), n=1, cutoff=0.72)
    return cand[m[0]] if m else None

def soccer_upcoming_espn(games):
    added = 0
    rng = f"{TODAY_ET.strftime('%Y%m%d')}-{(TODAY_ET + dt.timedelta(days=8)).strftime('%Y%m%d')}"
    have = {(g["date"], g["a"], g["h"]) for g in games}
    for div, code in ESPN_SOCCER.items():
        known = {g["h"] for g in games if g.get("lg") == div} | {g["a"] for g in games if g.get("lg") == div}
        evs = []
        for k in range(-3, 8):                           # one request per day (ESPN rejects ranges); past 3 days give final scores
            js = get_json(f"{ESPN}/soccer/{code}/scoreboard", {"dates": (TODAY_ET + dt.timedelta(days=k)).strftime("%Y%m%d")})
            evs += (js or {}).get("events", []) or []
        for ev in evs:
            try:
                comp = ev["competitions"][0]
                state = ((comp.get("status") or {}).get("type") or {}).get("state")
                if state not in ("pre", "post"): continue
                home = next(c for c in comp["competitors"] if c["homeAway"] == "home")
                away = next(c for c in comp["competitors"] if c["homeAway"] == "away")
                h = _team_match(home["team"].get("displayName") or home["team"].get("name"), known)
                a = _team_match(away["team"].get("displayName") or away["team"].get("name"), known)
                if not h or not a: continue
                date, time_ = et(ev["date"])
                if state == "post":                          # final score, so soccer picks grade the same night
                    try: FINALS[f"soccer|{date}|{a}|{h}"] = [int(away.get("score") or 0), int(home.get("score") or 0)]
                    except Exception: pass
                    continue
                if (date, a, h) in have: continue
                o = (comp.get("odds") or [{}])[0] or {}
                ml = o.get("moneyline") or {}
                pick = lambda side: next((v for v in [((ml.get(side) or {}).get(st) or {}).get("odds") for st in ("close", "current", "open")] if v not in (None, "")), None)
                toint = lambda v: (100 if str(v).upper() in ("EVEN", "EV") else int(float(str(v).replace("+", "")))) if v not in (None, "") else None
                hml = (o.get("homeTeamOdds") or {}).get("moneyLine") or toint(pick("home"))
                aml = (o.get("awayTeamOdds") or {}).get("moneyLine") or toint(pick("away"))
                dml = (o.get("drawOdds") or {}).get("moneyLine") or toint(pick("draw"))
                games.append(dict(season=season_year(7), date=date, time=time_, a=a, h=h, **{"as": None}, hs=None, sl=None,
                                  tot=float(o["overUnder"]) if o.get("overUnder") is not None else None, aml=aml, hml=hml, dml=dml, div=0, lg=div))
                have.add((date, a, h)); added += 1
            except Exception as e:
                log(f"  soccer espn skip: {e}")
    log(f"Soccer ESPN fixtures: {added} added")
    return added

# ---------------------------------------------------------------- golf (ESPN PGA Tour + Kalshi/Polymarket winner prices)
def norm(name):
    import unicodedata
    n = unicodedata.normalize("NFD", str(name or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", "", n)).strip()

def _golf_events(js):
    return (js or {}).get("events") or []

def _golf_field(ev):
    comp = (ev.get("competitions") or [{}])[0]
    out = []
    for i, c in enumerate(comp.get("competitors") or []):
        ath = c.get("athlete") or {}
        name = ath.get("displayName") or ath.get("fullName")
        if not name: continue
        st = c.get("status") or {}
        pos = ((st.get("position") or {}).get("displayName")) or None
        score = c.get("score")
        if isinstance(score, dict): score = score.get("displayValue")
        thru = st.get("thru") if st.get("thru") not in (None, 0) else ((st.get("type") or {}).get("shortDetail") or None)
        out.append({"n": name, "pos": pos, "score": score, "thru": thru, "order": c.get("sortOrder") or i + 1,
                    "rounds": len([l for l in (c.get("linescores") or []) if l.get("value") is not None or l.get("displayValue")])})
    out.sort(key=lambda p: p["order"])
    most = max((p["rounds"] for p in out), default=0)
    rank = 0
    for i, p in enumerate(out):
        if i == 0 or p["score"] != out[i - 1]["score"]: rank = i + 1
        if not p["pos"]:
            if most >= 4 and 0 < p["rounds"] <= 2: p["pos"] = "MC"
            else:
                tie = (i > 0 and out[i - 1]["score"] == p["score"]) or (i + 1 < len(out) and out[i + 1]["score"] == p["score"])
                p["pos"] = ("T" if tie else "") + str(rank)
    return out

def _finish(pos):
    if not pos: return None
    p = str(pos).upper().replace("T", "")
    return int(p) if p.isdigit() else ("MC" if "CUT" in p or p == "MC" else p[:3])

def build_golf():
    base = f"{ESPN}/golf/pga/scoreboard"
    js = get_json(base)
    evs = _golf_events(js)
    if not evs: log("Golf: no event"); return None
    ev = evs[0]
    comp = (ev.get("competitions") or [{}])[0]
    start = (ev.get("date") or "")[:10]
    G = {"event": {"name": ev.get("name") or ev.get("shortName"), "start": ev.get("date"), "end": ev.get("endDate"),
                   "state": ((ev.get("status") or {}).get("type") or {}).get("state") or ((comp.get("status") or {}).get("type") or {}).get("state"),
                   "course": ((comp.get("venue") or {}).get("fullName")) or ((ev.get("courses") or [{}])[0].get("name"))},
         "players": _golf_field(ev)}
    names = {norm(p["n"]): p for p in G["players"]}
    try: d0 = dt.date.fromisoformat(start)
    except Exception: d0 = TODAY_ET
    # recent form: the previous 8 weekly events
    form = {}
    for k in range(1, 9):
        day = d0 - dt.timedelta(days=7 * k)
        for pe in _golf_events(get_json(base, {"dates": day.strftime("%Y%m%d")})):
            if pe.get("id") == ev.get("id"): continue
            for p in _golf_field(pe):
                f = _finish(p["pos"])
                if f is not None and norm(p["n"]) in names: form.setdefault(norm(p["n"]), []).append(f)
            break
    # last year at this event (same week a year earlier)
    last = {}
    key_words = {w for w in norm(G["event"]["name"] or "").split() if len(w) > 3 and w not in ("championship", "open", "classic", "invitational", "tournament")}
    for pe in _golf_events(get_json(base, {"dates": (d0 - dt.timedelta(days=364)).strftime("%Y%m%d")})):
        if not key_words & set(norm(pe.get("name") or "").split()): break
        for p in _golf_field(pe):
            if norm(p["n"]) in names: last[norm(p["n"])] = _finish(p["pos"])
        G["event"]["lastYearName"] = pe.get("name"); break
    for p in G["players"]:
        p["form"] = form.get(norm(p["n"]), [])[:6]; p["last"] = last.get(norm(p["n"]))
    # winner markets
    hits = 0
    for tag in ("golf", "pga-tour", "pga"):
        pj = get_json(f"{POLY}/events", {"tag_slug": tag, "active": "true", "closed": "false", "limit": 100})
        if not isinstance(pj, list): continue
        for pev in pj:
            title = (pev.get("title") or "").lower()
            if not any(w in title for w in norm(G["event"]["name"] or "").split()[:2]) or "win" not in title: continue
            for m in pev.get("markets") or []:
                q = m.get("question") or m.get("groupItemTitle") or ""
                who = m.get("groupItemTitle") or re.sub(r"^Will (.*?) win.*$", r"\1", q)
                try: price = float((json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices"))[0])
                except Exception: continue
                p = names.get(norm(who))
                if p and 0 < price < 1: p["p"] = round(price, 4); hits += 1
            break
        if hits: break
    kh = 0
    for series in ("KXPGATOUR", "KXPGA", "KXGOLF"):
        kj = get_json(f"{KALSHI}/events", {"series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 50})
        for kev in (kj or {}).get("events", []) or []:
            for m in kev.get("markets") or []:
                p = names.get(norm(m.get("yes_sub_title") or ""))
                if not p: continue
                bid, ask = float(m.get("yes_bid_dollars") or 0), float(m.get("yes_ask_dollars") or 0)
                if ask: p["k"] = {"bid": bid, "ask": ask}; kh += 1
        if kh: break
    log(f"Golf: {G['event']['name']} ({len(G['players'])} players, form for {len(form)}, Polymarket {hits}, Kalshi {kh})")
    return G

# ---------------------------------------------------------------- college football: this week's Top 25 from ESPN
def cfb_rankings():
    js = get_json(f"{ESPN}/football/college-football/rankings")
    polls = (js or {}).get("rankings") or []
    pick = next((p for p in polls if "playoff" in (p.get("name") or "").lower()), None) or \
           next((p for p in polls if (p.get("type") == "ap") or "ap" in (p.get("shortName") or "").lower().split()), None) or (polls[0] if polls else None)
    if not pick: log("CFB rankings: none"); return None
    ranks = {}
    for r in pick.get("ranks") or []:
        ab = ((r.get("team") or {}).get("abbreviation") or "").upper()
        if ab and r.get("current"): ranks[ab] = int(r["current"])
    log(f"CFB rankings: {pick.get('name')} ({len(ranks)} teams)")
    return {"poll": pick.get("name"), "headline": pick.get("headline") or pick.get("shortHeadline"), "ranks": ranks}

# ---------------------------------------------------------------- money vs bets (DraftKings + Circa splits via SharpAPI, optional)
SPLIT_LEAGUES = {"nfl": "nfl", "nba": "nba", "nhl": "nhl", "mlb": "mlb", "ncaab": "ncaab", "cfb": "ncaaf"}
def betting_splits():
    key = os.environ.get("SHARPAPI_KEY", "").strip()
    if not key: return None
    rows = []
    for sp, lg in SPLIT_LEAGUES.items():
        off = 0
        while True:
            try:
                r = requests.get("https://api.sharpapi.io/api/v1/splits", params={"league": lg, "sportsbook": "draftkings,circa", "limit": 200, "offset": off},
                                 headers={**UA, "X-API-Key": key}, timeout=30)
            except Exception as e:
                log(f"  splits {sp}: {e}"); break
            if r.status_code != 200: log(f"  splits {sp}: HTTP {r.status_code}"); break
            js = r.json()
            for d in js.get("data") or []:
                keep = lambda m: {k: (d.get(m) or {}).get(k) for k in ("handle_pct", "bets_pct", "line", "away_odds", "home_odds")}
                rows.append({"sp": sp, "away": d.get("away_team"), "home": d.get("home_team"), "book": d.get("sportsbook"),
                             "spread": keep("spread"), "total": keep("total"), "ml": keep("moneyline"), "at": d.get("fetched_at")})
            pg = js.get("pagination") or {}
            if not pg.get("has_more"): break
            off = pg.get("next_offset") or off + 200
    log(f"Splits: {len(rows)} rows")
    return rows

# ---------------------------------------------------------------- main
def main():
    os.makedirs(DATA, exist_ok=True)
    FINALS.update(load("finals.json", {}))
    old = {}
    try:
        with open(os.path.join(DATA, "bundle.js")) as f:
            txt = f.read(); old = json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
    except Exception: pass
    B = {}
    def step(name, fn):
        try: return fn()
        except Exception:
            log(f"{name} failed:\n{traceback.format_exc()}"); return None

    nfl = step("nfl", build_nfl);                B["NFLV_ROWS"] = nfl or old.get("NFLV_ROWS")
    nba = step("nba", build_nba)
    nhl = step("nhl", build_nhl)
    mlb = step("mlb", build_mlb)
    cfb = step("cfb", build_cfb)

    archive = {}
    for sp, res in (("nba", nba and nba[0]), ("nhl", nhl), ("mlb", mlb and mlb[0])):
        lines = step(f"espn {sp}", lambda sp=sp: espn_archive(sp)) or load(f"lines_{sp}.json", {})
        if res: archive[sp] = merge_lines(res, lines)
    all_lines = {}
    for sp in ("nba", "nhl", "mlb"):
        all_lines[sp] = load(f"lines_{sp}.json", {})
    for sp in ("nfl", "cfb"):
        all_lines[sp] = step(f"espn {sp}", lambda sp=sp: espn_archive(sp)) or load(f"lines_{sp}.json", {})
    nc_lines = step("espn ncaab", lambda: espn_archive("ncaab")) or {}
    all_lines["ncaab"] = nc_lines
    ncb = step("ncaab", build_ncaab)
    nc = ncb[0] if ncb else []
    if nc:
        archive["ncaab"] = merge_lines(nc, nc_lines)
        B["NCAAB_ROWS"], B["NCAAB_NAMES"], B["NCAAB_CONF"] = to_rows(nc), ncb[1], ncb[2]
    else:
        for k in ("NCAAB_ROWS", "NCAAB_NAMES", "NCAAB_CONF"): B[k] = old.get(k)
    soc = step("soccer", build_soccer)
    B["SOCCER_ROWS"] = to_rows(soc, extra=True) if soc else old.get("SOCCER_ROWS")
    B["GOLF"] = step("golf", build_golf) or old.get("GOLF")
    B["SPLITS"] = step("splits", betting_splits) or (old.get("SPLITS") if os.environ.get("SHARPAPI_KEY") else None)

    if nba: B["NBA_ROWS"], B["NBA_NAMES"], B["NBA_DIVS"] = to_rows(nba[0]), nba[1], NBA_DIV
    else:
        for k in ("NBA_ROWS", "NBA_NAMES", "NBA_DIVS"): B[k] = old.get(k)
    B["NHL_ROWS"] = to_rows(nhl) if nhl else old.get("NHL_ROWS")
    if mlb: B["MLB_ROWS"], B["MLB_NAMES"], B["MLB_DIV"] = to_rows(mlb[0]), mlb[1], MLB_DIV
    else:
        for k in ("MLB_ROWS", "MLB_NAMES", "MLB_DIV"): B[k] = old.get(k)
    if cfb: B["CFB_ROWS"], B["CFB_NAMES"], B["CFB_CONF"] = to_rows(cfb[0]), cfb[1], cfb[2]
    rk = step("cfb rankings", cfb_rankings)
    if rk and B.get("CFB_ROWS"):
        B["CFB_RANK"] = rk
        for r in B["CFB_ROWS"]:                           # upcoming games show this week's ranking, not the schedule file's
            if r[5] is None and r[1] >= TODAY_ET.isoformat():
                r[16], r[17] = rk["ranks"].get(r[3]), rk["ranks"].get(r[4])
    else:
        for k in ("CFB_ROWS", "CFB_NAMES", "CFB_CONF"): B[k] = old.get(k)
    B["ARCHIVE"] = archive

    # prediction markets, matched to our schedule
    nfl_games = [dict(date=r[2], time=r[3], a=r[4], h=r[5], **{"as": r[6]}) for r in (B.get("NFLV_ROWS") or [])]
    sched = {"nfl": (nfl_games, NFL_FULL), "nhl": (nhl or [], NHL_FULL),
             "nba": (nba[0] if nba else [], nba[1] if nba else {}), "mlb": (mlb[0] if mlb else [], mlb[1] if mlb else {}),
             "cfb": (cfb[0] if cfb else [], cfb[1] if cfb else {}), "ncaab": (nc, ncb[1] if ncb else {})}
    MK = {}
    for sp, (games, names) in sched.items():
        c = candidates(sp, games, names)
        k = step(f"kalshi {sp}", lambda sp=sp, c=c: kalshi(sp, c)) or {}
        p = step(f"polymarket {sp}", lambda sp=sp, c=c: polymarket(sp, c)) or {}
        recs = []
        for key in set(k) | set(p):
            d, a, h = key.split("|")
            recs.append({"date": d, "a": a, "h": h, "k": k.get(key), "p": p.get(key)})
        if recs: MK[sp] = sorted(recs, key=lambda r: r["date"])
    B["MARKETS"] = MK
    B["MARKETS_TIME"] = NOW.isoformat(timespec="minutes")

    # hourly snapshot of lines + market prices for move alerts
    def mid(x):
        if not x: return None
        return round((x["bid"] + x["ask"]) / 2, 3) if x.get("bid") and x.get("ask") else (x.get("last") or None)
    snaps = {}
    for sp, lines in all_lines.items():
        for key, o in (lines or {}).items():
            if o.get("ts", "")[:13] == NOW.isoformat(timespec="minutes")[:13] and key.split("|")[0] >= TODAY_ET.isoformat():
                po = None
                if o.get("oo") is not None and o.get("uo") is not None:
                    a_, b_ = _imp(o["oo"]), _imp(o["uo"]); po = round(a_ / (a_ + b_), 3)
                snaps[f"{sp}|{key}"] = {"sl": o.get("sl"), "tot": o.get("tot"), "hml": o.get("hml"), "po": po}
    for sp, recs in MK.items():
        for r in recs:
            st = ((all_lines.get(sp) or {}).get(f"{r['date']}|{r['a']}|{r['h']}") or {}).get("start")
            if r["date"] < TODAY_ET.isoformat(): continue
            if st and dt.datetime.fromisoformat(st.replace("Z", "+00:00")) <= NOW: continue      # game already started: in-play price
            if not st and r["date"] == TODAY_ET.isoformat() and NOW.astimezone(ET).hour >= 19: continue
            s = snaps.setdefault(f"{sp}|{r['date']}|{r['a']}|{r['h']}", {})
            s["k"] = mid((r.get("k") or {}).get("h")); s["p"] = (r.get("p") or {}).get("h")
    B["HISTORY"] = step("history", lambda: update_history(snaps)) or load("history.json", {})
    nfl_names = {}
    B["INJURIES"] = {sp: step(f"injuries {sp}", lambda sp=sp: injuries(sp, nfl_names)) or (old.get("INJURIES") or {}).get(sp, {})
                     for sp in ("nfl", "nba", "nhl", "mlb")}
    INJ.clear(); INJ.update(B["INJURIES"])                 # injury report at pick time, for tagging picks
    B["PICKS"] = step("picks", lambda: make_and_grade_picks(all_lines, MK, B["HISTORY"], B)) or load("picks.json", None)
    if SAMPLES: save("espn_odds_sample.json", SAMPLES)
    cut = (TODAY_ET - dt.timedelta(days=14)).isoformat()
    save("finals.json", {k: v for k, v in FINALS.items() if k.split("|")[1] >= cut})

    wx_new = step("weather", lambda: weather(B["NFLV_ROWS"])) or {}
    wx_old = {k: v for k, v in (old.get("WEATHER") or {}).items() if k.split("|")[1] >= TODAY_ET.isoformat()}
    B["WEATHER"] = {**wx_old, **wx_new}                      # keep earlier forecasts when a run's lookups fail
    B["NFL_WX"] = NFL_WX or old.get("NFL_WX") or {}
    o = step("odds", odds)
    if o and o[0]: B["ODDS"], B["ODDS_TIME"] = o
    B["ODDSX"] = step("odds more", odds_more) or {}
    B["PROPS"] = step("props bundle", props_bundle) or {}
    B["PROPPICKS"] = step("prop picks", prop_picks_run) or load("prop_picks.json", None)
    LAB_B["B"] = B
    B["LAB"] = step("lab", lambda: lab_run(MK, sched)) or load("lab_picks.json", None)
    B["UPDATED"] = NOW.astimezone(ET).strftime("%b %-d, %Y %-I:%M %p ET")
    B["UPDATED_ISO"] = NOW.isoformat(timespec="minutes")
    B = {k: v for k, v in B.items() if v is not None}
    with open(os.path.join(DATA, "bundle.js"), "w") as f:
        f.write("window.SLB=" + json.dumps(B, separators=(",", ":")) + ";\n")
    with open(os.path.join(DATA, "last_run.txt"), "w") as f: f.write("\n".join(LOG) + "\n")
    log(f"Wrote bundle.js ({os.path.getsize(os.path.join(DATA, 'bundle.js'))//1024} KB)")

if __name__ == "__main__":
    main()
