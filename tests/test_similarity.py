"""Hand-checked tests for similarity.py and panel.py. Run: python3 -m pytest tests -q"""
import math
import panel
import similarity as s

T0, T1 = s.TABLE_START, s.TABLE_END


def test_cosine_raw_tf():
    a, b = ["the", "cat", "the"], ["the", "dog"]
    # TF vectors over {the,cat,dog}: (2,1,0) and (1,0,1): dot=2, norms sqrt5, sqrt2
    assert math.isclose(s.cosine(a, b), 2 / math.sqrt(10))


def test_jaccard_sets():
    assert math.isclose(s.jaccard(["a", "a", "b"], ["b", "c"]), 1 / 3)


def test_minedit_word_level():
    # one substitution in 4 words -> 1 - 1/4
    assert math.isclose(s.minedit("we face tariff risk".split(), "we face export risk".split()), 0.75)


def test_simple_c():
    # 1 word changed, 1 word added: (1 + 1) / (4 + 5)
    c = s.simple_c("we face tariff risk".split(), "we face export control risk".split())
    assert math.isclose(c, 2 / 9)


def test_stopwords_kept_numbers_not_tokens():
    assert s.tokens("In 2024 the sales rose 12%") == ["in", "the", "sales", "rose"]


def test_prose_with_numbers_is_kept():
    line = "In 2024 net sales rose 12% to $391,035 million, compared with 2023."
    assert s.strip_numeric_tables(line) == line


def test_numeric_table_dropped_text_table_kept():
    txt = "\n".join(["prose before", T0, "Revenue\\t1,234\\t5,678\\t9,012", T1,
                      T0, "Item 1A.\\tRisk Factors", T1, "prose after"])
    out = s.strip_numeric_tables(txt)
    assert "1,234" not in out and "Risk Factors" in out and "prose after" in out


def test_short_paragraph_counts_in_similarity():
    a = "We face tariff risk.\nOur business depends on many factors that could change."
    b = "We face export control risk.\nOur business depends on many factors that could change."
    assert s.compare_texts(a, b)["cosine"] < 1


def test_identical_texts():
    t = "Our results may fluctuate significantly from quarter to quarter."
    r = s.compare_texts(t, t)
    assert r["cosine"] == r["jaccard"] == r["minedit"] == 1 and r["simple_c"] == 0


def test_paragraph_matching_threshold():
    old = "Our results may fluctuate significantly from quarter to quarter due to many factors."
    new = old + "\nWe may pause development of our next generation manufacturing process node."
    m = s.match_paragraphs(old, new)
    assert len(m["added"]) == 1 and m["removed"] == []


def test_panel_simple_similarity_and_quintiles():
    rows = [{"simple_c": c, "filed": f"2020-0{i % 9 + 1}-01", "x": c} for i, c in enumerate([0.1, 0.2, 0.4])]
    panel.simple_similarity(rows)
    assert math.isclose(rows[2]["sim_simple"], 0) and math.isclose(rows[0]["sim_simple"], 0.75)
    rows = [{"filed": "2020-01-01", "x": v} for v in range(10)] + [{"filed": "2021-01-01", "x": 0.5},
                                                                   {"filed": "2021-01-01", "x": 9}]
    panel.quintiles(rows, "x")
    assert rows[-2]["x_q"] == 1 and rows[-1]["x_q"] == 5


def test_length_adjustment_removes_length_trend():
    rows = [{"cosine": 1 - (0.3 - 0.00001 * n), "words_new": n} for n in range(1000, 21000, 1000)]
    panel.length_adjusted(rows)
    assert all(abs(r["bt_score"]) < 1e-6 for r in rows)


def test_back_reference_is_not_a_new_estimate_change():
    import detectors
    txt = ("Excluding the impact of the change in accounting estimate, gross margin percentage increased 2 points.\n"
           "Effective July 1, 2022, we changed the estimated useful lives of our server equipment; this change in accounting estimate reduced depreciation.")
    f = [x for x in detectors.classify_sentences(txt) if x["category"] == "estimate_change"]
    assert [x["boilerplate"] for x in f] == [True, False]


def test_reference_format_detected():
    import edgar
    assert edgar.Section("ok", "Item 1A. Risk Factors. There have been no material changes from the risk factors described in our Form 10-K.").format == "reference"
    assert edgar.Section("ok", "Item 1A. Risk Factors. Our business faces intense competition.").format == "full"


def test_missing_text_gives_nan_not_zero():
    r = s.compare_texts("", "Our results may fluctuate.")
    assert all(math.isnan(r[k]) for k in ("cosine", "jaccard", "minedit", "simple_c"))  # not "totally changed"
    assert r["missing"] == "old"
    r = s.compare_texts("", "")
    assert all(math.isnan(r[k]) for k in ("cosine", "jaccard", "minedit", "simple_c"))


def test_only_numeric_tables_counts_as_missing():
    t = "\n".join([T0, "Revenue\t1,234\t5,678", T1])
    assert math.isnan(s.compare_texts(t, t)["cosine"])


def test_panel_steps_skip_missing():
    rows = [{"simple_c": 0.2, "filed": "2020-01-01"}, {"simple_c": float("nan"), "filed": "2020-01-01"},
            {"filed": "2020-01-01"}]
    panel.simple_similarity(rows)
    assert rows[0]["sim_simple"] == 0 and math.isnan(rows[1]["sim_simple"]) and math.isnan(rows[2]["sim_simple"])
    rows = [{"cosine": 0.9, "words_new": n} for n in range(100, 1300, 100)] + [{"cosine": float("nan"), "words_new": 5}]
    panel.length_adjusted(rows)
    assert "bt_score" not in rows[-1] and all("bt_score" in r for r in rows[:-1])
    rows = [{"filed": "2020-01-01", "x": v} for v in range(10)] + [{"filed": "2021-01-01", "x": float("nan")}]
    panel.quintiles(rows, "x")
    assert "x_q" not in rows[-1]


def test_negated_and_conditional_are_not_changes():
    import detectors
    neg = "The outcome of the investigation did not result in restatement of previously issued financial statements and this was disclosed in a press release."
    cond = "If the actual amounts subsequently paid differ from the above estimated amounts, the differences will be recorded in the year fully paid as a change in accounting estimate."
    for t in (neg, cond):
        assert all(x["boilerplate"] for x in detectors.classify_sentences(t))


def test_basis_after_caveat_ignored():
    import detectors
    t = ("The geographical disclosures on revenue are based on the location of customers and do not reflect "
         "the geographies where the actual delivery of services takes place.")
    x = [f for f in detectors.classify_sentences(t) if f["category"].startswith("geographic")]
    assert x and "ship_to_location" not in x[0]["bases"]
