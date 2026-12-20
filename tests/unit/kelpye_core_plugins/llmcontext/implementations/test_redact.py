"""The bundled Redactor: the vendored gitleaks rules, each checked against a
secret it must catch, replacing only the secret."""

from __future__ import annotations

import random
import string

import pytest

from kelpye_core_plugins.llmcontext.implementations.redact import GitleaksRedactor, load_rules

UPPER, LOWER, DIGITS = string.ascii_uppercase, string.ascii_lowercase, string.digits
ALNUM = UPPER + LOWER + DIGITS
HEX = DIGITS + "abcdef"


def rand(alphabet: str, n: int, seed: int = 7) -> str:
    r = random.Random(seed * 1000 + n)
    return "".join(r.choice(alphabet) for _ in range(n))


SAMPLES: dict[str, str] = {
    "aws-access-token": "AKIA" + rand(UPPER + "234567", 16),
    "gcp-api-key": "AIza" + rand(ALNUM, 35),
    "anthropic-api-key": "sk-ant-api03-" + rand(ALNUM, 93) + "AA",
    "anthropic-admin-api-key": "sk-ant-admin01-" + rand(ALNUM, 93) + "AA",
    "openai-api-key": "sk-proj-" + rand(ALNUM, 74) + "T3BlbkFJ" + rand(ALNUM, 74, 8),
    "huggingface-access-token": "hf_" + rand(UPPER + LOWER, 34),
    "github-pat": "ghp_" + rand(ALNUM, 36),
    "github-fine-grained-pat": "github_pat_" + rand(ALNUM, 82),
    "github-oauth": "gho_" + rand(ALNUM, 36),
    "github-app-token": "ghs_" + rand(ALNUM, 36),
    "github-refresh-token": "ghr_" + rand(ALNUM, 36),
    "gitlab-pat": "glpat-" + rand(ALNUM, 20),
    "gitlab-ptt": "glptt-" + rand(HEX, 40),
    "slack-bot-token": "xoxb-" + rand(DIGITS, 11) + "-" + rand(DIGITS, 12) + rand(ALNUM, 24),
    "slack-user-token": "xoxp-" + "-".join(rand(DIGITS, 11, s) for s in (1, 2, 3)) + "-" + rand(ALNUM, 32),
    "slack-app-token": "xapp-1-A" + rand(UPPER + DIGITS, 10) + "-" + rand(DIGITS, 13) + "-" + rand(LOWER + DIGITS, 64),
    "slack-webhook-url": "https://hooks.slack.com/services/" + rand(ALNUM, 44),
    "sendgrid-api-token": "SG." + rand(ALNUM, 22) + "." + rand(ALNUM, 43),
    "twilio-api-key": "SK" + rand(HEX, 32),
    "stripe-access-token": "sk_live_" + rand(ALNUM, 24),
    "shopify-access-token": "shpat_" + rand(HEX, 32),
    "npm-access-token": "npm_" + rand(LOWER + DIGITS, 36),
    "pypi-upload-token": "pypi-AgEIcHlwaS5vcmc" + rand(ALNUM, 60),
    "digitalocean-pat": "dop_v1_" + rand(HEX, 64),
    "hashicorp-tf-api-token": rand(LOWER + DIGITS, 14) + ".atlasv1." + rand(LOWER + DIGITS, 65),
    "databricks-api-token": "dapi" + rand(HEX, 32),
    "grafana-cloud-api-token": "glc_" + rand(ALNUM, 40),
    "doppler-api-token": "dp.pt." + rand(ALNUM, 43),
    "postman-api-token": "PMAK-" + rand(HEX, 24) + "-" + rand(HEX, 34),
    "linear-api-key": "lin_api_" + rand(ALNUM, 40),
    "private-key": "-----BEGIN RSA PRIVATE KEY-----\n" + rand(ALNUM + "+/", 64) + "\n" + rand(ALNUM + "+/", 64, 9)
                   + "\n-----END RSA PRIVATE KEY-----",
    "jwt": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4ifQ."
           "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
    "age-secret-key": "AGE-SECRET-KEY-1" + rand("QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L", 58),
}


def test_the_vendored_rules_are_the_chosen_ones() -> None:
    assert {r.rule.id for r in load_rules()} == set(SAMPLES)
    assert {r.id for r in GitleaksRedactor().rules()} == set(SAMPLES)


@pytest.mark.parametrize("rule", sorted(SAMPLES))
def test_each_rule_catches_its_secret_and_only_the_secret(rule: str) -> None:
    secret = SAMPLES[rule]
    got = GitleaksRedactor().redact(f'token = "{secret}"\nnext line')
    assert got.text == f'token = "[redacted:{rule}]"\nnext line'
    assert got.counts == ((rule, 1),)


def test_secret_group_only_is_replaced_and_counts_add_up() -> None:
    key = SAMPLES["gcp-api-key"]
    text = f"a={key};\nb={key} {SAMPLES['github-pat']}"
    got = GitleaksRedactor().redact(text)
    assert got.text == "a=[redacted:gcp-api-key];\nb=[redacted:gcp-api-key] [redacted:github-pat]"
    assert dict(got.counts) == {"gcp-api-key": 2, "github-pat": 1}


def test_low_entropy_and_missing_keywords_are_left_alone() -> None:
    plain = "ghp_" + "a" * 36  # entropy 0.0 after the prefix is too low
    assert GitleaksRedactor().redact(plain).counts == ()
    assert GitleaksRedactor().redact("nothing secret here").text == "nothing secret here"


def test_redact_off_skips_rules() -> None:
    text = f"{SAMPLES['github-pat']} {SAMPLES['stripe-access-token']}"
    got = GitleaksRedactor(lambda: frozenset({"github-pat"})).redact(text)
    assert got.text == f"{SAMPLES['github-pat']} [redacted:stripe-access-token]"
    assert "github-pat" not in {r.id for r in GitleaksRedactor(lambda: frozenset({"github-pat"})).rules()}
