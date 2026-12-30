import httpx
import pytest

from app.services import site_inspector as si


@pytest.fixture
def public_dns(monkeypatch):
    async def allow(url):
        return None
    monkeypatch.setattr(si, "_assert_public", allow)


def serve(pages, status=200):
    def handler(request):
        body = pages.get(request.url.path)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(status if body else 404, html=body or "missing")
    return httpx.MockTransport(handler)


FILLER = "<p>" + "We build property software for landlords in Dubai. " * 20 + "</p>"


async def test_reads_contacts_socials_and_subpages(public_dns):
    home = (
        "<title>Acme</title><script>var x='hidden@acme.com'</script>" + FILLER +
        '<a href="mailto:Info@acme.com?subject=x">mail</a><a href="tel:+97145551234">call</a>'
        '<a href="https://ae.linkedin.com/company/acme/">in</a><a href="https://twitter.com/share?u=1">s</a>'
        '<a href="/our-team">Our team</a><a href="/careers">Careers</a><img src="logo@2x.png">'
    )
    report = await si.inspect_site(
        "acme.com", 4, serve({"/": home, "/our-team": "<h1>Jane</h1> <h2>Doe</h2> CTO", "/careers": "Jobs"})
    )
    assert report.status == si.LIVE
    assert report.emails == ["info@acme.com"]
    assert report.phones == ["+97145551234"]
    assert report.socials == {"linkedin": "https://www.linkedin.com/company/acme"}
    assert report.careers_url == "https://acme.com/careers"
    assert report.mentions("Jane Doe") and not report.mentions("Jane") and not report.mentions("John Doe")


async def test_placeholder_detected_but_not_on_full_pages(public_dns):
    parked = await si.inspect_site("a.com", transport=serve({"/": "<title>Coming Soon</title>"}))
    assert parked.status == si.PLACEHOLDER
    real = await si.inspect_site("a.com", transport=serve({"/": FILLER + "New towers coming soon"}))
    assert real.status == si.LIVE


async def test_blocked_and_missing_sites(public_dns):
    assert (await si.inspect_site("a.com", transport=serve({"/": "no"}, 403))).status == si.BLOCKED
    assert (await si.inspect_site("a.com", transport=serve({}))).status == si.UNREACHABLE


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://169.254.169.254/latest/meta-data", "http://10.0.0.5",
    "http://[::1]/", "http://localhost", "ftp://example.com", "http://1.1.1.1:5432",
])
async def test_refuses_internal_addresses(url):
    with pytest.raises(si.UnsafeUrlError):
        await si._assert_public(url)


async def test_redirect_to_internal_address_is_refused():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/admin"})

    report = await si.inspect_site("http://1.1.1.1", transport=httpx.MockTransport(handler))
    assert report.status == si.UNREACHABLE
    assert [c.rstrip("/") for c in calls] == ["http://1.1.1.1"]


@pytest.mark.parametrize("platform,url,ok", [
    ("linkedin", "https://www.linkedin.com/company/acme/about", True),
    ("linkedin", "https://www.linkedin.com/in/someone", False),
    ("twitter", "@AstronEnergySA", False),
    ("facebook", "Astron Energy South Africa (@AstronEnergy)", False),
    ("youtube", "A YouTube channel named Coraly exists", False),
    ("instagram", "https://www.instagram.com/makyee.uae/", True),
])
def test_match_social(platform, url, ok):
    assert bool(si.match_social(platform, url)) is ok


def test_same_site():
    assert si.same_site("info@mail.acme.com", "https://www.acme.com/x")
    assert not si.same_site("x@notacme.com", "https://acme.com")
    assert not si.same_site(None, None)


def test_cloudflare_email():
    key = 0x5A
    encoded = bytes([key] + [b ^ key for b in b"hi@acme.com"]).hex()
    _, emails, _ = si.parse_page("https://acme.com", f'<span data-cfemail="{encoded}"></span>')
    assert emails == ["hi@acme.com"]


def test_careers_link_is_not_confused_with_work_orders():
    links = [("https://a.com/pages/fm-jobs-work-orders", "FM Jobs & Work Orders"), ("https://a.com/jobs", "Jobs")]
    home = si.SitePage("https://a.com", "A", "", links)
    assert dict(si._pick_subpages(home, 4)) == {"careers": "https://a.com/jobs"}


def test_prompt_text_lists_profiles_and_openings():
    report = si.SiteReport(si.LIVE, "https://a.com", pages=[
        si.SitePage("https://a.com", "A", "x", [("https://linkedin.com/in/jane", "Jane"), ("https://a.com/x", "X")]),
        si.SitePage("https://a.com/careers", "C", "y", [("https://a.com/pricing", "Pricing"), ("https://a.com/careers/ai", "AI Engineer")], "careers"),
    ])
    text = report.as_prompt_text()
    assert "Jane: https://linkedin.com/in/jane" in text and "AI Engineer: https://a.com/careers/ai" in text
    assert "https://a.com/x" not in text and "pricing" not in text


@pytest.mark.parametrize("name,text,ok", [
    ("Smart AE", "Welcome to SmartAE", True), ("Trophy Group", "TrophyStays Dubai", False),
    ("Exalogic Consulting (RealCube)", "RealCube platform", True), ("Acme L.L.C", "ACME", True),
])
def test_mentions_company(name, text, ok):
    site = si.SiteReport(si.LIVE, "https://x.com", pages=[si.SitePage("https://x.com", "", text)])
    assert si.mentions_company(site, name) is ok
