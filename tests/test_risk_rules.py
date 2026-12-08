"""Unit tests for deterministic risk-rule checks covering all 9 checklist categories."""

from __future__ import annotations

from app.agent import run_rule_checks


def test_rule_checks_detect_all_nine_checklist_categories():
    sample_contract = """
    1. Unlimited Liability. Vendor accepts unlimited liability for all damages arising under this agreement.
    2. Indemnification. Contractor shall indemnify, defend, and hold harmless Client from any and all claims.
    3. Term. This Agreement shall automatically renew for successive one-year terms unless cancelled 60 days prior.
    4. Termination. Client may terminate immediately without notice at any time for any reason.
    5. Non-Compete. Freelancer agrees to a two-year non-compete covering all competing software businesses.
    6. Intellectual Property. All work made for hire and all intellectual property rights shall belong exclusively to Client.
    7. Governing Law. This contract is governed by the laws of Delaware with exclusive jurisdiction in Wilmington.
    8. Payment. Invoices incur a late-payment penalty of 5% per week and Client follows a pay when paid policy.
    9. Amendments. Client may unilaterally modify this agreement at any time in its sole discretion.
    """

    flags = run_rule_checks(sample_contract)
    categories = {flag.category for flag in flags}

    expected = {
        "Unlimited Liability",
        "One-Sided Indemnity",
        "Auto-Renewal",
        "Termination Without Notice",
        "Non-Compete",
        "IP Assignment",
        "Unfavourable Jurisdiction",
        "Late-Payment Penalties",
        "Unilateral Changes",
    }
    assert expected.issubset(categories)
    for flag in flags:
        assert flag.severity in {"High", "Medium", "Low"}
        assert flag.clause_text
        assert flag.reason
        assert flag.safer_alternative


def test_rule_checks_return_empty_on_benign_contract():
    benign = (
        "This Consulting Agreement begins on January 1, 2027. "
        "Client will pay Consultant $5,000 within 15 days of invoice. "
        "Either party may end the project with 30 days written notice."
    )
    assert run_rule_checks(benign) == []
