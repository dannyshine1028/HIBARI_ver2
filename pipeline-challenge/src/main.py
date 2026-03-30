#!/usr/bin/env python3
"""
Anomaly Detection Pipeline Challenge - Solution
Detects anomalous events from e-commerce order and access log data.
"""

import csv
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta

INPUT_DIR = os.environ.get("INPUT_DIR", "data/input")
OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "output")
REFERENCE_DATE = datetime(2025, 1, 31)


# =============================================================================
# Data Loading
# =============================================================================

def load_orders():
    orders = []
    with open(os.path.join(INPUT_DIR, "orders.csv"), "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            orders.append(row)
    return orders


def load_products():
    with open(os.path.join(INPUT_DIR, "products.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def load_access_logs():
    logs = []
    with open(os.path.join(INPUT_DIR, "access_logs.jsonl"), "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                logs.append(json.loads(line))
    return logs


def parse_date(date_str):
    try:
        if "T" in date_str:
            return datetime.strptime(date_str, "%Y-%m-%dT%H:%M:%SZ")
        else:
            return datetime.strptime(date_str, "%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def get_valid_completed_orders(orders, products_map):
    valid = []
    for o in orders:
        if o.get("status") != "completed":
            continue
        if not o.get("product_id") or not o.get("total_amount"):
            continue
        if o["product_id"] not in products_map:
            continue
        try:
            total = float(o["total_amount"])
        except (ValueError, TypeError):
            continue
        order_date = parse_date(o.get("order_date", ""))
        if order_date is None:
            continue
        valid.append({
            **o,
            "_total_amount": total,
            "_order_date": order_date,
            "_quantity": int(o.get("quantity", 1)),
            "_unit_price": float(o.get("unit_price", 0))
        })
    return valid


# =============================================================================
# Anomaly Detection
# =============================================================================

def detect_anomalies(orders, products, access_logs):
    print("  Anomaly Detection...")
    products_map = {p["product_id"]: p for p in products}
    valid_orders = get_valid_completed_orders(orders, products_map)

    all_orders_with_dates = []
    for o in orders:
        od = parse_date(o.get("order_date", ""))
        if od is None:
            continue
        try:
            total = float(o.get("total_amount", 0))
        except (ValueError, TypeError):
            continue
        try:
            unit_price = float(o.get("unit_price", 0))
        except (ValueError, TypeError):
            unit_price = 0
        all_orders_with_dates.append({
            **o,
            "_total_amount": total,
            "_order_date": od,
            "_unit_price": unit_price
        })

    anomalies = []

    # Rule 1: suspicious_order - per-user z-score on order amounts
    user_order_amounts = defaultdict(list)
    sorted_orders = sorted(valid_orders, key=lambda x: x["_order_date"])
    for o in sorted_orders:
        uid = o["user_id"]
        amounts = user_order_amounts[uid]
        if len(amounts) >= 2:
            mean_val = sum(amounts) / len(amounts)
            stddev_val = math.sqrt(sum((a - mean_val) ** 2 for a in amounts) / len(amounts))
            if stddev_val > 0:
                threshold = mean_val + 3 * stddev_val
                if o["_total_amount"] >= threshold:
                    deviation_factor = (o["_total_amount"] - mean_val) / stddev_val
                    anomalies.append({
                        "type": "suspicious_order",
                        "entity_id": uid,
                        "timestamp": o["order_date"],
                        "_timestamp_dt": o["_order_date"],
                        "details": {
                            "metric": "order_amount",
                            "value": round(o["_total_amount"], 2),
                            "threshold": round(threshold, 2),
                            "deviation_factor": round(deviation_factor, 2)
                        }
                    })
        amounts.append(o["_total_amount"])

    # Rule 2: rapid_orders - 3+ orders within 10 minutes
    user_orders_sorted = defaultdict(list)
    for o in all_orders_with_dates:
        user_orders_sorted[o["user_id"]].append(o)

    for uid, user_ords in user_orders_sorted.items():
        user_ords.sort(key=lambda x: x["_order_date"])
        for i in range(len(user_ords)):
            window_end = user_ords[i]["_order_date"] + timedelta(minutes=10)
            count = 0
            for j in range(i, len(user_ords)):
                if user_ords[j]["_order_date"] <= window_end:
                    count += 1
                else:
                    break
            if count >= 3:
                deviation_factor = count / 3.0
                anomalies.append({
                    "type": "rapid_orders",
                    "entity_id": uid,
                    "timestamp": user_ords[i]["order_date"],
                    "_timestamp_dt": user_ords[i]["_order_date"],
                    "details": {
                        "metric": "order_count_10min",
                        "value": float(count),
                        "threshold": 3.0,
                        "deviation_factor": round(deviation_factor, 2)
                    }
                })
                break

    # Rule 3: unusual_access - 100+ accesses from same IP in 1 hour
    ip_logs = defaultdict(list)
    for log in access_logs:
        ts = parse_date(log["timestamp"])
        if ts:
            ip_logs[log["ip_address"]].append({"timestamp": log["timestamp"], "_ts": ts})

    for ip, logs in ip_logs.items():
        logs.sort(key=lambda x: x["_ts"])
        for i in range(len(logs)):
            window_end = logs[i]["_ts"] + timedelta(hours=1)
            count = 0
            for j in range(i, len(logs)):
                if logs[j]["_ts"] <= window_end:
                    count += 1
                else:
                    break
            if count >= 100:
                deviation_factor = count / 100.0
                anomalies.append({
                    "type": "unusual_access",
                    "entity_id": ip,
                    "timestamp": logs[i]["timestamp"],
                    "_timestamp_dt": logs[i]["_ts"],
                    "details": {
                        "metric": "access_count_1h",
                        "value": float(count),
                        "threshold": 100.0,
                        "deviation_factor": round(deviation_factor, 2)
                    }
                })
                break

    # Rule 4: price_mismatch - unit price differs >=5% from product master
    for o in all_orders_with_dates:
        pid = o.get("product_id", "")
        if pid not in products_map:
            continue
        product_price = products_map[pid]["price"]
        order_unit_price = o["_unit_price"]
        if product_price == 0:
            continue
        diff_pct = abs(order_unit_price - product_price) / product_price * 100
        if diff_pct >= 5.0:
            deviation_factor = diff_pct / 5.0
            anomalies.append({
                "type": "price_mismatch",
                "entity_id": o.get("user_id", ""),
                "timestamp": o.get("order_date", ""),
                "_timestamp_dt": o["_order_date"],
                "details": {
                    "metric": "price_difference_pct",
                    "value": round(diff_pct, 2),
                    "threshold": 5.0,
                    "deviation_factor": round(deviation_factor, 2)
                }
            })

    # Sort by timestamp
    anomalies.sort(key=lambda x: x["_timestamp_dt"])

    # Determine severity
    entity_types = defaultdict(set)
    for a in anomalies:
        entity_types[a["entity_id"]].add(a["type"])

    result = []
    for idx, a in enumerate(anomalies, 1):
        df = a["details"]["deviation_factor"]
        multi_type = len(entity_types[a["entity_id"]]) >= 2

        if df >= 5.0 or multi_type:
            severity = "high"
        elif df >= 3.0:
            severity = "medium"
        else:
            severity = "low"

        result.append({
            "anomaly_id": f"A{idx:03d}",
            "type": a["type"],
            "entity_id": a["entity_id"],
            "timestamp": a["timestamp"],
            "severity": severity,
            "details": a["details"]
        })

    filepath = os.path.join(OUTPUT_DIR, "anomalies.json")
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print(f"    -> {len(result)} anomalies written")
    return result


# =============================================================================
# Main
# =============================================================================

def main():
    print("=" * 60)
    print("Anomaly Detection Pipeline - Starting")
    print(f"  Input:  {INPUT_DIR}")
    print(f"  Output: {OUTPUT_DIR}")
    print("=" * 60)

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    print("\nLoading data...")
    orders = load_orders()
    products = load_products()
    access_logs = load_access_logs()
    print(f"  Orders: {len(orders)}, Products: {len(products)}, Logs: {len(access_logs)}")

    print("\nProcessing...")
    detect_anomalies(orders, products, access_logs)

    # Write completion marker
    with open(os.path.join(OUTPUT_DIR, ".done"), "w") as f:
        f.write("done\n")

    print("\n" + "=" * 60)
    print("Pipeline completed successfully!")
    print("=" * 60)


if __name__ == "__main__":
    main()
