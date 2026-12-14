from ghostium.proxy.quality import Quality, verdict


def test_residential_matching_os_is_clean():
    assert verdict(Quality("1.2.3.4", hosting=False, tcp_os="Windows"), "Windows") == []


def test_datacenter_and_os_mismatch_warn():
    w = verdict(Quality("1.2.3.4", hosting=True, tcp_os="Linux"), "Windows")
    assert any("datacenter" in x for x in w) and any("Linux" in x for x in w)


def test_mobile_carrier_on_proxy_list_is_not_flagged():
    # carrier NAT ranges often sit on proxy lists; real phones share them
    assert verdict(Quality("1.2.3.4", flagged_proxy=True, mobile=True, tcp_os="Windows"), "Windows") == []
