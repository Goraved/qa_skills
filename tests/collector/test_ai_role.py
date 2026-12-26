"""Invented sentences, one per meaning. ai_labels.csv holds the measured agreement on real vacancies."""

import pytest

from corpus_ui import ai_role, stats
from tests.collector.test_ui import row, sk


@pytest.mark.parametrize(
    ("text", "flags"),
    [
        ("Write test cases with pytest and Postman.", set()),
        ("Experience with Claude or Copilot is a plus.", {"uses"}),
        ("Використовувати AI-інструменти у щоденній роботі.", {"uses"}),
        ("Use ChatGPT for test ideas and critically review the output.", {"uses", "review"}),
        ("You will be testing AI agents and their answers.", {"uses", "tests"}),
        ("We are building an AI-powered platform for retail.", {"context"}),
        ("We use AI to assess candidates in the recruitment process.", {"context"}),
        ("", set()),
    ],
)
def test_flags(text, flags):
    assert set(ai_role.roles(text)) == flags


def test_every_label_is_a_known_flag():
    labels = ai_role.labels()
    assert len(labels) > 100 and set().union(*labels.values()) <= set(ai_role.MEASURED)


def test_agreement_counts_only_vacancies_that_are_still_there():
    truth = {("a", "1"): {"uses"}, ("a", "2"): set(), ("a", "3"): {"uses"}, ("a", "gone"): {"uses"}}
    texts = {("a", "1"): "Use Claude daily.", ("a", "2"): "Use Claude daily.", ("a", "3"): "Manual testing."}
    got = ai_role.agreement(texts, truth)["uses"]
    assert (got["tp"], got["fp"], got["fn"]) == (1, [("a", "2")], [("a", "3")])


def test_profile_compares_vacancies_with_equally_many_skills():
    """A long text names more of everything; that alone must not look like an effect of AI."""
    many = sk("Docker", "SQL", "Postman", "Jira", "Git", "Linux", "Selenium", "Python")
    rows = [row("dou", f"a{i}", f"a{i}", skills=many, ai={"uses": "x"}) for i in range(40)]
    rows += [row("dou", f"b{i}", f"b{i}", skills=many) for i in range(40)]
    rows += [row("dou", f"c{i}", f"c{i}", skills=sk("Python")) for i in range(60)]
    assert stats.ai(rows)["profile"] == []
    fewer = {k: v for k, v in many.items() if k != "Docker"} | sk("Allure")
    rows[40:80] = [row("dou", f"b{i}", f"b{i}", skills=fewer) for i in range(40)]
    found = {p["skill"]: (p["here"], p["same"]) for p in stats.ai(rows)["profile"]}
    assert found == {"Docker": (100.0, 0.0), "Allure": (0.0, 100.0)}
