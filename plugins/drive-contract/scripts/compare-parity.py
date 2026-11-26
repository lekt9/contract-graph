#!/usr/bin/env python3
"""Compare normalized original, proxy, and rendered numeric snapshots."""

import argparse
import json
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


def load_snapshot(path):
    data = json.loads(path.read_text(), parse_float=Decimal)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected an object")
    scope = data.get("scope")
    values = data.get("values")
    if not isinstance(scope, dict) or not scope or not isinstance(values, dict) or not values:
        raise ValueError(f"{path}: provide nonempty scope and values objects")
    metrics = {}
    for metric, value in values.items():
        if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
            raise ValueError(f"{path}: {metric} must be numeric")
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise ValueError(f"{path}: {metric} must be numeric") from None
        if not number.is_finite():
            raise ValueError(f"{path}: {metric} must be finite")
        metrics[metric] = number
    return scope, metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("proxy", type=Path)
    parser.add_argument("rendered", type=Path)
    parser.add_argument("--places", type=int, default=2, help="decimal places shown in the UI")
    args = parser.parse_args()
    if not 0 <= args.places <= 12:
        parser.error("--places must be between 0 and 12")
    try:
        original_scope, original = load_snapshot(args.original)
        proxy_scope, proxy = load_snapshot(args.proxy)
        rendered_scope, rendered = load_snapshot(args.rendered)
    except (OSError, ValueError) as error:
        print(f"Input error: {error}", file=sys.stderr)
        return 2

    if not original_scope == proxy_scope == rendered_scope:
        print("FAIL: source, proxy, and rendered scope differ")
        return 1
    if not original.keys() == proxy.keys() == rendered.keys():
        print("FAIL: source, proxy, and rendered metric inventories differ")
        return 1

    precision = Decimal(1).scaleb(-args.places)
    drift = []
    for metric, upstream in original.items():
        if proxy[metric] != upstream:
            drift.append(f"{metric}: source and proxy differ")
        try:
            display_value = upstream.quantize(precision, rounding=ROUND_HALF_UP)
        except InvalidOperation:
            print(f"Input error: {metric} exceeds the supported decimal range", file=sys.stderr)
            return 2
        if rendered[metric] != display_value:
            drift.append(f"{metric}: rendered value differs at {args.places} decimal places")
    if drift:
        print("FAIL: " + "\nFAIL: ".join(drift))
        return 1

    print(f"PASS: {len(original)} metrics agree across source, proxy, and rendered UI")
    return 0


if __name__ == "__main__":
    sys.exit(main())
