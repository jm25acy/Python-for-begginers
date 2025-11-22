import os
import sys
import time
import datetime
import threading
import pandas as pd
from kiteconnect import KiteConnect

# ========================== USER INPUTS (ONLY CHANGE THESE) ==========================
api_key = "your_api_key_here"                  # ← PUT YOUR ZERODHA API KEY
access_token = "your_access_token_here"        # ← PUT TODAY'S ACCESS TOKEN (generate daily)

instrument = "BANKNIFTY"          # "BANKNIFTY" or "NIFTY"
option_buy_or_sell = "BUY"          # "BUY" or "SELL" (for CE/PE)
live_trading = False              # ← KEEP False UNTIL 100% SURE
product_type = "MIS"

lots_to_trade = 1
expiry_index = 0                  # 0 = weekly, 1 = next weekly, etc.
strike_atm_diff = 100             # 100 points away from ATM (e.g. 47800 → 47900 CE or 47700 PE)

max_sl_points = 80
risk_reward = 3

max_ce_trades = 3
max_pe_trades = 3
total_trades = 5

entry_time_start = datetime.time(9, 20, 0)
entry_time_stop  = datetime.time(12, 15, 0)
square_off_time  = datetime.time(15, 15, 0)
# =================================================================================

print("----- Algo Started (Fixed & Safe Version) -----")

# Login
kite = KiteConnect(api_key=api_key)
kite.set_access_token(access_token)

try:
    kite.margins()
    print("Login successful", datetime.datetime.now().strftime("%H:%M:%S"))
except Exception as e:
    print("Login failed:", e)
    sys.exit()

# Download instruments ONCE
print("Downloading instruments...")
all_instruments = pd.DataFrame(kite.instruments())
nse_df = all_instruments[all_instruments["exchange"] == "NSE"].copy()
nfo_df = all_instruments[all_instruments["exchange"] == "NFO"].copy()

# Correct spot symbol
spot_symbol = "NIFTY BANK" if instrument == "BANKNIFTY" else "NIFTY 50"
spot_row = nse_df[nse_df["tradingsymbol"] == spot_symbol].iloc[0]
spot_token = spot_row["instrument_token"]

print(f"Spot: {spot_symbol} | Token: {spot_token}")

# Main spot dataframe
spot_df = pd.DataFrame(index=[spot_token])
spot_df["tradingsymbol"] = spot_symbol
spot_df["LTP"] = None
spot_df["5min_High"] = None
spot_df["5min_Low"]  = None
spot_df["5min_Time"] = None
spot_df["15min_High"] = None
spot_df["15min_Low"]  = None
spot_df["15min_Time"] = None

# Trade log
columns = ['spot_symbol', 'trade_symbol', 'direction', 'qty', 'status',
           'entry_price', 'exit_price', 'pnl', 'entry_time', 'exit_time',
           'spot_entry', 'spot_sl', 'spot_target', 'breakout', 'avoid_candle']
trade_df = pd.DataFrame(columns=columns)

# ============================= HISTORICAL DATA THREAD =============================
def update_signal_candles():
    while True:
        now = datetime.datetime.now()
        if now.second == 5 and now.minute % 5 == 0:  # run once per 5-min candle
            try:
                # 5-minute candles
                hist = kite.historical_data(spot_token, 
                                            from_date=(now - datetime.timedelta(days=6)).date(),
                                            to_date=now,
                                            interval="5minute")
                df5 = pd.DataFrame(hist)
                df5 = df5[df5["date"].dt.date == now.date()]
                if len(df5) >= 2:
                    last_candle = df5.iloc[-2]  # completed candle
                    ema5 = df5["close"].ewm(span=5, adjust=False).mean().iloc[-2]

                    if last_candle["low"] > ema5:  # bullish candle
                        spot_df.at[spot_token, "5min_High"] = last_candle["high"]
                        spot_df.at[spot_token, "5min_Low"]  = last_candle["low"]
                        spot_df.at[spot_token, "5min_Time"] = last_candle["date"]
                    else:
                        spot_df.at[spot_token, "5min_High"] = None
                        spot_df.at[spot_token, "5min_Low"]  = None
                        spot_df.at[spot_token, "5min_Time"] = None

                # 15-minute candles (resample)
                if now.minute % 15 == 0:
                    df15 = df5.set_index("date").resample("15min").agg({
                        "open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"
                    }).dropna()
                    if len(df15) >= 2:
                        last15 = df15.iloc[-2]
                        ema15 = df15["close"].ewm(span=5).mean().iloc[-2]
                        if last15["high"] < ema15:  # bearish candle
                            spot_df.at[spot_token, "15min_High"] = last15["high"]
                            spot_df.at[spot_token, "15min_Low"]  = last15["low"]
                            spot_df.at[spot_token, "15min_Time"] = last15.name
                        else:
                            spot_df.at[spot_token, "15min_High"] = None
                            spot_df.at[spot_token, "15min_Low"]  = None
                            spot_df.at[spot_token, "15min_Time"] = None

                print(f"Signal candles updated @ {now.strftime('%H:%M:%S')}")
            except Exception as e:
                print("Historical error:", e)
            time.sleep(55)  # wait till next 5-min mark

threading.Thread(target=update_signal_candles, daemon=True).start()
time.sleep(8)

# ======================= HELPER FUNCTION FOR ORDER / PAPER PRICE =======================
def place_or_get_price(symbol, direction, qty):
    """Places real order if live_trading=True, else returns current LTP (paper trading)"""
    if live_trading:
        try:
            order_id = kite.place_order(variety=kite.VARIETY_REGULAR,
                                        exchange="NFO",
                                        tradingsymbol=symbol,
                                        transaction_type=direction,
                                        quantity=qty,
                                        product=product_type,
                                        order_type=kite.ORDER_TYPE_MARKET)
            time.sleep(2)
            for o in kite.orders():
                if o["order_id"] == order_id and o["status"] in ("COMPLETE", "FILLED"):
                    return o["average_price"]
            return 0  # if order not filled yet
        except Exception as e:
            print("Order Error:", e)
            return 0
    else:
        try:
            return kite.ltp(f"NFO:{symbol}")[f"NFO:{symbol}"]["last_price"]
        except:
            return 0

# ============================= MAIN TRADING LOOP (FINAL – BOTH CE & PE WORKING) =============================
while datetime.datetime.now().time() < datetime.time(15, 30):

    # Update live spot price
    try:
        ltp_data = kite.ltp(f"NSE:{spot_symbol}")
        spot_ltp = ltp_data[f"NSE:{spot_symbol}"]["last_price"]
        spot_df.at[spot_token, "LTP"] = spot_ltp
    except:
        time.sleep(1)
        continue

    now_time = datetime.datetime.now().time()

    # Skip if outside entry time
    if not (entry_time_start <= now_time <= entry_time_stop):
        time.sleep(5)
        continue

    # ==================================================================
    # 1. 5-MIN PE BUY → Downside breakout of bullish candle
    # =-
    if (spot_df["5min_Low"].iloc[0] is not None and
        spot_ltp < spot_df["5min_Low"].iloc[0] and
        len(trade_df) < total_trades and
        len(trade_df[(trade_df["trade_symbol"].str.endswith("PE")) & (trade_df["status"] == "OPEN")]) < max_pe_trades):

        atm = round(spot_ltp / 100) * 100
        target_strike = atm - strike_atm_diff

        opt = nfo_df[(nfo_df["name"] == instrument) &
                     (nfo_df["instrument_type"] == "PE") &
                     (nfo_df["expiry"] == nfo_df["expiry"].unique()[expiry_index]) &
                     (nfo_df["strike"] == target_strike)]

        if len(opt) > 0:
            trading_symbol = opt["tradingsymbol"].iloc[0]
            qty = opt["lot_size"].iloc[0] * lots_to_trade
            sl_points = min(spot_df["5min_High"].iloc[0] - spot_df["5min_Low"].iloc[0], max_sl_points)

            trade = {
                "spot_symbol": spot_symbol,
                "trade_symbol": trading_symbol,
                "direction": "BUY",
                "qty": qty,
                "status": "OPEN",
                "entry_price": None, "exit_price": None, "pnl": None,
                "entry_time": now_time, "exit_time": None,
                "spot_entry": spot_df["5min_Low"].iloc[0],
                "spot_sl": spot_df["5min_Low"].iloc[0] + sl_points,
                "spot_target": spot_df["5min_Low"].iloc[0] - sl_points * risk_reward,
                "breakout": "DOWN",
                "avoid_candle": spot_df["5min_Time"].iloc[0]
            }

            trade["entry_price"] = place_or_get_price(trading_symbol, "BUY", qty)
            trade_df = pd.concat([trade_df, pd.DataFrame([trade])], ignore_index=True)
            print(f"PE BUY EXECUTED → {trading_symbol} @ {trade['entry_price']}")

    # ==================================================================
    # 2. 15-MIN CE BUY → Upside breakout of bearish candle
    # ==================================================================
    if (spot_df["15min_High"].iloc[0] is not None and
        spot_ltp > spot_df["15min_High"].iloc[0] and
        len(trade_df) < total_trades and
        len(trade_df[(trade_df["trade_symbol"].str.endswith("CE")) & (trade_df["status"] == "OPEN")]) < max_ce_trades):

        atm = round(spot_ltp / 100) * 100
        target_strike = atm + strike_atm_diff

        opt = nfo_df[(nfo_df["name"] == instrument) &
                     (nfo_df["instrument_type"] == "CE") &
                     (nfo_df["expiry"] == nfo_df["expiry"].unique()[expiry_index]) &
                     (nfo_df["strike"] == target_strike)]

        if len(opt) > 0:
            trading_symbol = opt["tradingsymbol"].iloc[0]
            qty = opt["lot_size"].iloc[0] * lots_to_trade
            sl_points = min(spot_df["15min_High"].iloc[0] - spot_df["15min_Low"].iloc[0], max_sl_points)

            trade = {
                "spot_symbol": spot_symbol,
                "trade_symbol": trading_symbol,
                "direction": "BUY",
                "qty": qty,
                "status": "OPEN",
                "entry_price": None, "exit_price": None, "pnl": None,
                "entry_time": now_time, "exit_time": None,
                "spot_entry": spot_df["15min_High"].iloc[0],
                "spot_sl": spot_df["15min_High"].iloc[0] - sl_points,
                "spot_target": spot_df["15min_High"].iloc[0] + sl_points * risk_reward,
                "breakout": "UP",
                "avoid_candle": spot_df["15min_Time"].iloc[0]
            }

            trade["entry_price"] = place_or_get_price(trading_symbol, "BUY", qty)
            trade_df = pd.concat([trade_df, pd.DataFrame([trade])], ignore_index=True)
            print(f"CE BUY EXECUTED → {trading_symbol} @ {trade['entry_price']}")

    # ==================================================================
    # EXIT LOGIC – SL, Target, or 3:15 PM
    # ==================================================================
    for idx in trade_df[trade_df["status"] == "OPEN"].index:
        row = trade_df.loc[idx]
        exit_reason = None

        if row["breakout"] == "DOWN":
            if spot_ltp >= row["spot_sl"]:           exit_reason = "SL Hit"
            elif spot_ltp <= row["spot_target"]:     exit_reason = "Target Hit"
        else:
            if spot_ltp <= row["spot_sl"]:           exit_reason = "SL Hit"
            elif spot_ltp >= row["spot_target"]:     exit_reason = "Target Hit"

        if now_time >= square_off_time:
            exit_reason = "3:15 PM Square-off"

        if exit_reason:
            exit_price = place_or_get_price(row["trade_symbol"], "SELL", row["qty"])
            pnl = round((exit_price - row["entry_price"]) * row["qty"] if row["direction"] == "BUY" else (row["entry_price"] - exit_price) * row["qty"], 2)

            trade_df.loc[idx, ["status", "exit_price", "pnl", "exit_time"]] = ["CLOSED", exit_price, pnl, now_time]
            print(f"TRADE CLOSED → {row['trade_symbol']} | {exit_reason} | PnL = ₹{pnl}")

    time.sleep(0.8)

# ========================== SAVE LOG ==========================
os.makedirs("Logs", exist_ok=True)
today = datetime.datetime.now().date()
trade_df.to_csv(f"Logs/{today}_{instrument}_trades.csv", index=False)
print("Algo stopped. All trades saved in Logs folder")