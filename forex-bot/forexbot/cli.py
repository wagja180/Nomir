"""واجهة سطر الأوامر.

  python -m forexbot scan       فحص الأزواج الآن وعرض الفرص
  python -m forexbot news       عرض الأخبار والأحداث الاقتصادية القادمة
  python -m forexbot run        تشغيل البوت بشكل مستمر
  python -m forexbot backtest   اختبار الاستراتيجية تاريخياً
  python -m forexbot status     الرصيد والصفقات (وضع المحاكاة)
  python -m forexbot optimize   تجربة عدة إعدادات وعرض أفضلها
  python -m forexbot telegram   إرسال رسالة اختبار إلى تيليجرام
  python -m forexbot market     حالة السوق الآن (السعر، الاتجاه، المؤشرات) لكل زوج
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

import yaml

from .backtest import run_backtest
from .candles import fmt_time
from .bot import ForexBot, format_signal
from .data import make_provider
from .strategy import TrendMomentumStrategy


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def optimize(cfg: dict, syms: list[str], tfs: list[str]) -> None:
    """يجرب عدة إعدادات (الإطار، قوة الإشارة، العائد/المخاطرة) ويرتب النتائج."""
    provider = make_provider(cfg.get("data", {}))
    risk = cfg.get("risk", {})
    spread = cfg.get("paper", {}).get("spread_pips", 1.0)
    rows = []
    for sym in syms:
        for tf in tfs:
            try:
                candles = provider.candles(sym, tf, 100000)
            except Exception as e:
                print(f"تعذّر جلب {sym} {tf}: {e}")
                continue
            base = TrendMomentumStrategy(cfg.get("strategy"))
            prepared = base.prepare(candles)  # المؤشرات لا تتغير بين التجارب
            print(f"... {sym} {tf}", flush=True)
            for ms in (50, 60, 70, 80):
                for rr in (1.5, 2.0, 3.0):
                    strat = TrendMomentumStrategy({**(cfg.get("strategy") or {}), "min_score": ms, "rr": rr})
                    st = run_backtest(candles, sym, strat, risk_pct=risk.get("risk_per_trade_pct", 1.0),
                                      spread_pips=spread, max_trades_per_day=risk.get("max_trades_per_day", 0),
                                      prepared=prepared).stats()
                    if st.get("trades", 0) >= 20:
                        rows.append((sym, tf, ms, rr, st))
    rows.sort(key=lambda r: -r[4]["profit_factor"])
    # جدول ضيق يناسب شاشة الهاتف
    print("\n   pair   tf  sc  rr | /day   PF   ret%   dd%")
    for sym, tf, ms, rr, st in rows[:15]:
        flag = "✅" if st["profit_factor"] >= 1.2 and st["max_drawdown_%"] > -20 else "  "
        print(f"{flag}{sym:6} {tf:2} {ms:2} {rr:3.1f} | {st['trades_per_day']:4.2f} {st['profit_factor']:4.2f}"
              f" {st['return_%']:+6.1f} {st['max_drawdown_%']:5.1f}")
    print("\nsc = أقل قوة إشارة، rr = العائد/المخاطرة، /day = صفقات في اليوم، PF = معامل الربح، "
          "ret = العائد، dd = أقصى تراجع")
    print("\n✅ = معامل ربح ≥ 1.2 وتراجع أقل من 20%. احذر: أفضل نتيجة من عدة تجارب قد تكون صدفة.")


def market_text(cfg: dict, syms: list[str], tf: str) -> str:
    """حالة كل زوج الآن حتى لو لم توجد إشارة (نص جاهز للطباعة أو تيليجرام)."""
    lines: list[str] = []
    out = lines.append
    from . import symbols as sy
    from .candles import fmt_time
    provider = make_provider(cfg.get("data", {}))
    strat = TrendMomentumStrategy(cfg.get("strategy"))
    p = strat.p
    out(f"📊 حالة السوق — الإطار {tf}")
    for sym in syms:
        try:
            c = provider.candles(sym, tf, 600)
        except Exception as e:
            out(f"\n{sym}: تعذّر جلب الأسعار ({e})")
            continue
        if len(c) < p["ema_slow"] + 2:
            out(f"\n{sym}: بيانات غير كافية")
            continue
        d = strat.prepare(c)
        i = len(d) - 1
        px, digits = d.close[i], (2 if sy.split(sym)[0] in ("XAU", "XAG") else 3 if "JPY" in sym else 5)
        ref = d.close[max(0, i - 6)]
        chg = 100 * (px - ref) / ref
        up = px > d.ema_s[i] and d.ema_f[i] > d.ema_s[i]
        down = px < d.ema_s[i] and d.ema_f[i] < d.ema_s[i]
        trend = "صاعد ▲" if up else "هابط ▼" if down else "عرضي ↔"
        htf = d.htf[i]
        htf_ok = (up and htf > 0) or (down and htf < 0)
        out(f"\n{sy.normalize(sym)}  {px:.{digits}f}   ({chg:+.2f}% آخر 6 شموع)   {fmt_time(c[-1].time)} UTC")
        out(f"  الاتجاه: {trend}   RSI {d.rsi[i]:.0f}   ADX {d.adx[i]:.0f}"
              f"   H4 {'يؤكد ✅' if htf_ok else 'لا يؤكد'}")
        sig = strat.signal_at(d, i, sym)
        if sig:
            out(f"  🎯 إشارة {'شراء' if sig.side == 'BUY' else 'بيع'} الآن! القوة {sig.score:.0f} — "
                  f"وقف {sig.stop_loss:.{digits}f} هدف {sig.take_profit:.{digits}f}")
            continue
        need = []
        if not (up or down):
            need.append("اتجاه واضح (السعر و EMA50 معاً فوق أو تحت EMA200)")
        else:
            if d.adx[i] < p["adx_min"]:
                need.append(f"قوة اتجاه أعلى (ADX ≥ {p['adx_min']})")
            need.append("زناد دخول: تقاطع MACD أو ارتداد RSI " +
                        ("فوق " + str(p["rsi_pullback"]) if up else "تحت " + str(100 - p["rsi_pullback"])))
        out("  ⏳ لا إشارة الآن. ينقص: " + "، ".join(need))
    return "\n".join(lines)


def market_report(cfg: dict, syms: list[str], tf: str) -> None:
    print(market_text(cfg, syms, tf))


def test_telegram() -> None:
    import urllib.error
    from .notifier import Notifier
    n = Notifier()
    if not (n.token and n.chat):
        print("❌ TELEGRAM_BOT_TOKEN أو TELEGRAM_CHAT_ID غير مضبوط. نفّذ: source $HOME/.bashrc")
        return
    if not n.telegram:
        print("❌ الرمز أو الرقم بصيغة خاطئة (انظر الرسالة أعلاه).")
        return
    print(f"الرقم: {n.chat}   الرمز يبدأ بـ: {n.token.split(':')[0]}:…")
    print("جارٍ الإرسال…", flush=True)
    try:
        n.send_telegram("✅ اختبار: البوت متصل بتيليجرام بنجاح")
        print("✅ تم! تفقّد تيليجرام.")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        if e.code == 401:
            print("❌ الرمز غير صحيح (ربما أُلغي). خذ الرمز الجديد من BotFather.")
        elif e.code in (400, 403):
            print("❌ تيليجرام رفض الإرسال: افتح بوتك في تيليجرام واضغط Start، وتأكد من رقم chat id.")
        else:
            print(f"❌ خطأ من تيليجرام {e.code}: {body[:200]}")
    except Exception as e:
        print(f"❌ تعذّر الوصول إلى api.telegram.org: {e}")
        print("   جرّب شبكة أخرى (واي فاي بدل 4G أو العكس). إن كان تيليجرام محجوباً في بلدك، شغّل VPN.")


def print_status(cfg: dict) -> None:
    from .broker import PaperBroker
    p = cfg.get("paper", {})
    start = float(p.get("balance", 10000.0))
    b = PaperBroker(p.get("state_file", "paper_state.json"), start)
    closed = b.history
    wins = sum(1 for t in closed if t.pnl > 0)
    print("💼 الحساب التجريبي")
    print(f"  الرصيد: {b.balance:,.2f} $   (البداية {start:,.2f} $)")
    print(f"  الربح/الخسارة المحقق: {b.balance - start:+,.2f} $")
    print(f"  الصفقات المغلقة: {len(closed)}" + (f"   الرابحة: {100 * wins / len(closed):.0f}%" if closed else ""))
    print(f"\n📂 الصفقات المفتوحة ({len(b.positions)}):")
    for t in b.positions:
        print(f"  {t.id} {t.symbol} {'شراء' if t.side == 'BUY' else 'بيع'}  دخول {t.entry:.5g}  "
              f"وقف {t.stop_loss:.5g}  هدف {t.take_profit:.5g}  ({t.opened_at[:16].replace('T', ' ')})")
    if not b.positions:
        print("  لا يوجد")
    print("\n📜 آخر الصفقات المغلقة:")
    for t in closed[-10:][::-1]:
        print(f"  {t.id} {t.symbol} {'شراء' if t.side == 'BUY' else 'بيع'}  {t.pnl:+,.2f} $  ({t.reason})")
    if not closed:
        print("  لا يوجد بعد")


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="forexbot", description="بوت تداول الفوركس")
    ap.add_argument("-c", "--config", default=os.environ.get("FOREXBOT_CONFIG", "config.yaml"))
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan")
    n = sub.add_parser("news")
    n.add_argument("--hours", type=float, default=24)
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("telegram")
    mk = sub.add_parser("market")
    mk.add_argument("--symbol", help="زوج أو عدة أزواج مفصولة بفاصلة، مثل XAUUSD,EURUSD")
    mk.add_argument("--timeframe", default=None)
    o = sub.add_parser("optimize")
    o.add_argument("--symbol", help="زوج أو عدة أزواج مفصولة بفاصلة، مثل XAUUSD,EURUSD")
    o.add_argument("--timeframes", default="H1,H4")
    b = sub.add_parser("backtest")
    b.add_argument("--symbol", help="زوج واحد (الافتراضي: كل الأزواج في الإعدادات)")
    b.add_argument("--timeframe", default=None)
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(a.config)

    if a.cmd == "backtest":
        provider = make_provider(cfg.get("data", {}))
        strat = TrendMomentumStrategy(cfg.get("strategy"))
        tf = a.timeframe or cfg.get("timeframe", "H1")
        risk = cfg.get("risk", {}).get("risk_per_trade_pct", 1.0)
        spread = cfg.get("paper", {}).get("spread_pips", 1.0)
        for sym in ([a.symbol] if a.symbol else cfg["symbols"]):
            candles = provider.candles(sym, tf, 100000)
            if not candles:
                print(f"\n=== {sym}: لا توجد بيانات ===")
                continue
            res = run_backtest(candles, sym, strat, risk_pct=risk, spread_pips=spread,
                               max_trades_per_day=cfg.get("risk", {}).get("max_trades_per_day", 0))
            print(f"\n=== {sym} {tf}  ({fmt_time(candles[0].time, '%Y-%m-%d')} → "
                  f"{fmt_time(candles[-1].time, '%Y-%m-%d')}) ===")
            for k, v in res.stats().items():
                print(f"  {k}: {v}")
        return

    if a.cmd == "optimize":
        optimize(cfg, a.symbol.split(",") if a.symbol else cfg["symbols"], a.timeframes.split(","))
        return

    if a.cmd == "market":
        market_report(cfg, a.symbol.split(",") if a.symbol else cfg["symbols"],
                      a.timeframe or cfg.get("timeframe", "H1"))
        return

    if a.cmd == "telegram":
        test_telegram()
        return

    if a.cmd == "status":
        print_status(cfg)
        return

    bot = ForexBot(cfg)
    if a.cmd == "news":
        print(bot.news_report(a.hours))
    elif a.cmd == "scan":
        sigs = bot.scan()
        if not sigs:
            print("لا توجد فرص مطابقة للشروط حالياً.")
        for s in sigs:
            print(format_signal(s), "\n")
    elif a.cmd == "run":
        try:
            bot.run()
        except KeyboardInterrupt:
            print("\nتم إيقاف البوت.")
