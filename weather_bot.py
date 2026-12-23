"""Run with streamlit run weather_bot.py"""
import streamlit as st
import requests, pandas as pd
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from statistics import NormalDist
from concurrent.futures import ThreadPoolExecutor
import re

API="https://external-api.kalshi.com/trade-api/v2/markets"
CITIES={
 "New York":("KXHIGHNY","CLINYC",40.78,-73.97,"America/New_York"),
 "Chicago":("KXHIGHCHI","CLIMDW",41.786,-87.752,"America/Chicago"),
 "Miami":("KXHIGHMIA","CLIMIA",25.795,-80.29,"America/New_York")}
def fetch(url,params):
    r=requests.get(url,params=params,timeout=12)
    r.raise_for_status()
    return r.json()

def read_city(city):
    series,station,lat,lon,zone=CITIES[city]
    out={}
    try:
        d=fetch("https://api.open-meteo.com/v1/forecast",dict(latitude=lat,longitude=lon,
            daily="temperature_2m_max",temperature_unit="fahrenheit",timezone=zone,
            models="gfs_seamless,ecmwf_ifs025"))["daily"]
        out["days"]=dict(zip(d["time"],zip(d["temperature_2m_max_gfs_seamless"],d["temperature_2m_max_ecmwf_ifs025"])))
    except Exception as e: out["forecast_error"]=str(e)
    try:
        out["markets"]=fetch(API,dict(series_ticker=series,status="open"))["markets"]
    except Exception as e: out["market_error"]=str(e)
    return out

@st.cache_data(ttl=290,show_spinner=False)
def load_batch(bucket):
    with ThreadPoolExecutor(3) as pool:
        return dict(zip(CITIES,pool.map(read_city,CITIES))),datetime.now(timezone.utc)

def bounds(m):
    t=m["strike_type"]
    if t=="less": return -999,m["cap_strike"]-1
    if t=="greater": return m["floor_strike"]+1,999
    if t=="between": return m["floor_strike"],m["cap_strike"]
    raise ValueError("Unsupported bracket")

def compare(ms,temps,sd):
    # Equal mixture of two normal forecasts, rounded to whole degrees.
    models=[NormalDist(t,sd) for t in temps]
    rows=[]
    end=-1000
    for m in sorted(ms,key=bounds):
        a,b=bounds(m)
        if a!=end+1 or b<a: raise ValueError("Incomplete range set")
        end=b
        p=sum(x.cdf(b+.5)-x.cdf(a-.5) for x in models)/2
        q=float(m.get("yes_ask_dollars") or 0)
        q=q if 0<q<1 else None
        rows.append(dict(ticker=m["ticker"],band=m["yes_sub_title"],probability=p,ask=q))
    if end!=999: raise ValueError("Missing top range")
    return rows

def board(city,data,offset,sd,now):
    series,station,_,_,zone=CITIES[city]
    day=now.astimezone(ZoneInfo(zone)).date()+timedelta(days=offset)
    event=series+"-"+day.strftime("%y%b%d").upper()
    st.subheader(city)
    st.caption(f"{station}  ·  {day:%a, %b %d}  ·  {event}")
    temps=data.get("days",{}).get(str(day))
    if not temps or None in temps:
        st.warning("No forecast for this date. "+data.get("forecast_error",""))
        return
    g,e=temps
    for col,label,v in zip(st.columns(3),["Model average","GFS","ECMWF"],[(g+e)/2,g,e]):
        col.metric(label,f"{v:.1f}°F")
    ms=[m for m in data.get("markets",[]) if m["event_ticker"]==event and datetime.fromisoformat(m["close_time"].replace("Z","+00:00"))>now]
    if not ms:
        st.info("No open quotes returned for this day. "+data.get("market_error",""))
        return
    with st.expander("Settlement rules from Kalshi"):
        for m in ms: st.write(m["rules_primary"])
        st.write(ms[0].get("rules_secondary",""))
    if not all(station in m["rules_primary"] for m in ms):
        st.warning("Station mismatch. Comparison paused.")
        return
    try: rows=compare(ms,temps,sd)
    except (KeyError,TypeError,ValueError):
        st.warning("Incomplete or unfamiliar brackets. Comparison paused.")
        return
    table=[]
    for r in rows:
        p,q=r["probability"],r["ask"]
        table.append({"High °F":r["band"],"Model %":round(p*100,2),
            "YES ask":f"{100*q:.1f}¢" if q else "—",
            "Gap (pp)":f"{100*(p-q):+.1f}" if q else "—"})
    st.dataframe(table,hide_index=True,width="stretch",column_config={
        "Model %":st.column_config.ProgressColumn("Model %",min_value=0,max_value=100,format="%.2f")})
    st.caption("Gap = model probability minus YES ask in percentage points, before costs. A dash means no usable ask.")
    if st.button("Log all ranges",key=event):
        st.session_state.log.extend(dict(snapshot=now.isoformat(),event=event,gfs=g,ecmwf=e,sd=sd,**r) for r in rows)
        st.success("Added to this session’s journal. Download below to keep it.")

@st.cache_data(ttl=600,show_spinner=False)
def winner(event):
    ms=fetch(API,dict(event_ticker=event))["markets"]
    yes=[m["ticker"] for m in ms if m.get("result")=="yes" and m.get("status")=="finalized"]
    return yes[0] if len(yes)==1 else None

def journal():
    st.subheader("Paper journal")
    st.caption("Session only. Export before closing or reloading. Import a saved CSV later to score it.")
    file=st.file_uploader("Import earlier journal",type="csv")
    df=pd.DataFrame(st.session_state.log)
    if file:
        try:
            old=pd.read_csv(file)
            if not {"snapshot","event","ticker","probability","band","ask","gfs","ecmwf","sd"}<=set(old): raise ValueError()
            df=pd.concat([old,df],ignore_index=True)
        except Exception:
            st.error("Use an unmodified journal CSV.")
            return
    if df.empty: return
    df=df.drop_duplicates(["snapshot","ticker"])
    st.download_button("Export journal CSV",df.to_csv(index=False),"weather_journal.csv","text/csv")
    st.dataframe(df.tail(12),hide_index=True)
    if st.button("Check final results"):
        scores=[]
        for event in df.event.unique()[:30]:
            if not re.fullmatch(r"KXHIGH(NY|CHI|MIA)-[0-9]{2}[A-Z]{3}[0-9]{2}",str(event)): continue
            try: win=winner(event)
            except Exception:
                st.warning(f"Result unavailable for {event}")
                continue
            if not win: continue
            for snap,x in df[df.event==event].groupby("snapshot"):
                if win not in x.ticker.values or abs(x.probability.sum()-1)>.0001: continue
                top=x.loc[x.probability.idxmax()]
                scores.append({"Event":event,"Saved UTC":snap,"Most likely":top.band,
                    "Actual":x[x.ticker==win].band.iloc[0],"Hit":bool(top.ticker==win),
                    "Brier":round(((x.probability-(x.ticker==win).astype(float))**2).sum(),4)})
        st.caption("First 30 distinct events only. Each snapshot is scored separately. Lower multiclass Brier scores are better (0 is perfect). Repeated snapshots are related.")
        if scores: st.dataframe(scores,hide_index=True)
        else: st.info("No matching finalized results yet.")

def main():
    st.set_page_config(page_title="Weather Lab",page_icon="🌤️",layout="centered")
    st.caption("WEATHER LAB   /   01     •     PAPER RESEARCH ONLY")
    st.title("Daily high tracker")
    st.write("Compare two temperature forecasts with Kalshi’s open ranges.")
    st.session_state.setdefault("log",[])
    day=st.radio("Local date",["Today","Tomorrow"],horizontal=True)
    sd=st.slider("Assumed forecast error per model (°F, standard deviation)",1.,8.,3.,.5)
    st.warning("Experimental probabilities. The 3°F default is uncalibrated. Today’s model highs can miss temperatures already recorded. No observed high is enforced.")
    with st.expander("How it works"):
        st.write("Each model gets equal weight and a normal error curve. We sum the probability within each whole-degree range using half-degree boundaries. Grid forecasts can differ from the official station and reporting window. Read the settlement rules. Quotes may be delayed. No orders are placed.")
    if st.button("Refresh sources"):
        load_batch.clear()
    @st.fragment(run_every="5m")
    def refresh():
        with st.spinner("Checking weather and open contracts…"):
            batch,now=load_batch(int(datetime.now().timestamp()//300))
        st.caption(f"Retrieved {now:%Y-%m-%d %H:%M UTC}  ·  Refreshes every 5 minutes while open")
        for tab,city in zip(st.tabs(list(CITIES)),CITIES):
            with tab: board(city,batch[city],int(day=="Tomorrow"),sd,now)
        st.divider()
        journal()
    refresh()
    st.markdown("Weather by [Open-Meteo](https://open-meteo.com/) • GFS / ECMWF • [Kalshi](https://kalshi.com/) market data")
if __name__=="__main__": main()
