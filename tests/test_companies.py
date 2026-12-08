import pytest

from tracker.companies import company_from_email


@pytest.mark.parametrize(
    "address, company",
    [
        ("jane@acme.com", "Acme"),
        ("jane@jobs.acme.com", "Acme"),  # subdomains are skipped
        ("recruiting@two-sigma.com", "Two Sigma"),
        ("prof@cs.berkeley.edu", "Berkeley"),
        ("jane@acme.co.uk", "Acme"),  # two-label country suffix
        ("jane@ibm.com", "IBM"),  # short single words are usually acronyms
        ("Jane@ACME.COM", "Acme"),
        ("friend@gmail.com", "gmail.com"),  # personal providers have no company
        ("not-an-address", "not-an-address"),
        ("", "Unknown"),
    ],
)
def test_company_from_email(address, company):
    assert company_from_email(address) == company
