import asyncio
import csv
import random
from collections import Counter

import pytest

from app import meta_label as ml
from app import super_scan_notify as ssn
from scripts import train_meta_label as tml


def test_triple_barrier():
    assert ml.triple_barrier_label([100, 101, 102], 100, 1.0, 1.5, 1.0, 30, 0.1)[0] == 1
    lab, net = ml.triple_barrier_label([100, 99.5, 98.9], 100, 1.0, 1.5, 1.0, 30, 0.1)
    assert lab == 0 and net == pytest.approx(-1.1)
    lab, net = ml.triple_barrier_label([100.1, 100.05], 100, 1.0, 1.5, 1.0, 30, 0.2)
    assert lab == 0 and net == pytest.approx(-0.15)
    # aynı mumda iki bariyer: muhafazakar alt
    assert ml.triple_barrier_label([(102, 98, 100)], 100, 1.0, 1.0, 1.0, 30, 0)[0] == 0
    # dikey bariyer horizon'da keser
    assert ml.triple_barrier_label([100, 100.2, 90], 100, 1.0, 5, 5, 2, 0)[1] == pytest.approx(0.2)


def test_features_missing():
    f = ml.extract_features({}, now_ts=0)
    assert f["score"] is None and f["hour_sin"] == 0.0
    v = ml.vectorize(f)
    assert len(v) == len(ml.FEATURE_NAMES) and all(x == x for x in v)
    f = ml.extract_features({"score": 70, "source_families": ["a", "b"], "mtf_direction": "up",
                             "radar": {"taker_buy_ratio": 0.6}, "ret3_pct": 1.0}, now_ts=3600 * 6)
    assert f["family_count"] == 2 and f["mtf_direction"] == 1.0 and f["taker_buy_ratio"] == 0.6


def _model(path, intercept=2.0):
    n = len(ml.FEATURE_NAMES)
    ml.save_model({"feature_names": list(ml.FEATURE_NAMES), "mean": [0.0] * n, "scale": [1.0] * n,
                   "coef": [0.0] * n, "intercept": intercept}, path)


def test_decide_modes(tmp_path, monkeypatch):
    p = tmp_path / "m.json"
    monkeypatch.setenv("META_LABEL_MODEL_PATH", str(p))
    assert ml.decide({"score": 1}) == (None, True)  # model yok
    _model(p, -3.0)
    monkeypatch.delenv("META_LABEL_MODE", raising=False)
    prob, allow = ml.decide({"score": 1})
    assert prob < 0.55 and allow is True  # shadow
    monkeypatch.setenv("META_LABEL_MODE", "filter")
    assert ml.decide({"score": 1})[1] is False
    _model(p, 3.0)
    assert ml.decide({"score": 1})[1] is True
    monkeypatch.setenv("META_LABEL_MODE", "off")
    assert ml.decide({"score": 1}) == (None, True)


def test_json_roundtrip(tmp_path):
    p = tmp_path / "m.json"
    _model(p, 0.0)
    m = ml.load_model(p)
    assert m["feature_names"] == list(ml.FEATURE_NAMES)
    assert ml.predict_proba({}, m) == pytest.approx(0.5)
    p.write_text("{bozuk")
    assert ml.load_model(p) is None


def test_hook(tmp_path, monkeypatch):
    p = tmp_path / "m.json"
    monkeypatch.setenv("META_LABEL_MODEL_PATH", str(p))
    _model(p, -3.0)
    item = {"symbol": "ABC_TRY", "score": 70, "super_score": 80}
    stats = Counter()
    notif = {"scan_evidence": {}}
    monkeypatch.delenv("META_LABEL_MODE", raising=False)
    assert ssn._meta_label_skip(item, notif, stats) is False
    assert notif["meta_prob"] < 0.55 and notif["scan_evidence"]["meta_prob"] == notif["meta_prob"]
    assert stats["would_block"] == 1
    monkeypatch.setenv("META_LABEL_MODE", "filter")
    assert ssn._meta_label_skip(item, {"scan_evidence": {}}, Counter()) is True
    assert ssn._meta_label_skip(None, None, Counter()) is False  # raise etmez


def _synth_csv(path, n=120):
    rnd = random.Random(1)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ts", "net_pnl", "horizon_min", "score", "atr_pct", "ret3"])
        for i in range(n):
            s = rnd.uniform(50, 100)
            pnl = (s - 75) / 25 + rnd.gauss(0, 0.3)
            w.writerow([1_700_000_000 + i * 600, round(pnl, 4), 5, round(s, 2), round(rnd.uniform(.5, 2), 2), round(rnd.gauss(0, 1), 2)])


def test_train_script(tmp_path):
    c, out = tmp_path / "d.csv", tmp_path / "out.json"
    _synth_csv(c)
    assert tml.main(["--csv", str(c), "--out", str(out)]) == 2 and not out.exists()  # n < 300
    assert tml.main(["--csv", str(c), "--min-n", "50", "--out", str(out)]) == 0
    assert ml.load_model(out)["n"] == 120
    # etiket skorla ilişkili ama PnL ters: seçilen net PnL <= tüm -> reddedilmeli
    rows = list(csv.reader(open(c)))
    with open(c, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(rows[0] + ["label"])
        for r in rows[1:]:
            hi = float(r[3]) > 75
            r[1] = str(-1.0 if hi else 0.5)
            w.writerow(r + [int(hi)])
    out2 = tmp_path / "o2.json"
    assert tml.main(["--csv", str(c), "--min-n", "50", "--out", str(out2)]) == 3 and not out2.exists()
