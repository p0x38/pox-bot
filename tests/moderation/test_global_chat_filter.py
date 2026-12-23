import pytest

from poxbot.features.moderation.global_chat_filter import (
    FilterAction,
    GlobalChatContentFilter,
)
from poxbot.features.moderation.patterns import DISALLOWED_CONTENT_RE


def _filter(**kwargs) -> GlobalChatContentFilter:
    return GlobalChatContentFilter(**kwargs)


def test_clean_content_is_allowed_without_a_fingerprint_key():
    result = _filter().inspect('Hello global chat!')

    assert result.action is FilterAction.ALLOW
    assert result.findings == ()
    assert result.message_fingerprint is None


def test_blocked_terms_use_whole_token_boundaries():
    content_filter = _filter(blocked_terms=('unsafe',))

    assert content_filter.inspect('This is unsafe!').action is FilterAction.BLOCK
    assert content_filter.inspect('safeguard').action is FilterAction.ALLOW


def test_disallowed_pattern_catches_formatting_variants_without_partial_matches():
    content_filter = _filter(blocked_patterns=(DISALLOWED_CONTENT_RE,))

    assert content_filter.inspect('n.e.g.a').action is FilterAction.BLOCK
    assert content_filter.inspect('Negative Space').action is FilterAction.ALLOW


@pytest.mark.parametrize('address', ['192.0.2.1', '2001:db8::1', '::1'])
def test_valid_ip_addresses_are_blocked(address: str):
    result = _filter().inspect(f'Contact the host at {address}')

    assert result.action is FilterAction.BLOCK
    assert result.reason_codes == ('ip_address',)


def test_invalid_ipv4_candidate_is_not_blocked():
    result = _filter().inspect('The value is 999.999.1.1')

    assert result.action is FilterAction.ALLOW


def test_email_addresses_are_blocked_without_echoing_the_address():
    result = _filter().inspect('Reach me at example@example.com')

    assert result.action is FilterAction.BLOCK
    assert result.reason_codes == ('email_address',)
    assert 'example@example.com' not in repr(result)


def test_phone_numbers_and_valid_coordinates_require_review():
    phone = _filter().inspect('Call 090-1234-5678')
    coordinates = _filter().inspect('Meet at 35.123456, 139.123456')

    assert phone.action is FilterAction.REVIEW
    assert phone.reason_codes == ('possible_phone_number',)
    assert coordinates.action is FilterAction.REVIEW
    assert coordinates.reason_codes == ('possible_coordinates',)


def test_out_of_range_coordinates_are_not_flagged():
    result = _filter().inspect('Coordinates: 91.123456, 181.123456')

    assert result.action is FilterAction.ALLOW


def test_blocked_domains_match_subdomains_but_not_suffix_lookalikes():
    content_filter = _filter(blocked_domains=('example.com',))

    blocked = content_filter.inspect('Visit https://sub.example.com/path')
    lookalike = content_filter.inspect('Visit https://example.com.attacker.test/path')

    assert blocked.action is FilterAction.BLOCK
    assert blocked.reason_codes == ('blocked_domain',)
    assert lookalike.action is FilterAction.ALLOW


def test_invalid_blocked_domains_are_rejected():
    with pytest.raises(ValueError, match='Invalid blocked domain'):
        _filter(blocked_domains=('https://example.com/path',))


def test_hmac_fingerprints_are_keyed_and_deterministic():
    first = _filter(fingerprint_key=b'a' * 32).inspect('Hello')
    same = _filter(fingerprint_key=b'a' * 32).inspect('hello')
    different = _filter(fingerprint_key=b'b' * 32).inspect('hello')

    assert first.message_fingerprint == same.message_fingerprint
    assert first.message_fingerprint != different.message_fingerprint


def test_fingerprint_keys_shorter_than_32_bytes_are_rejected():
    with pytest.raises(ValueError, match='at least 32 bytes'):
        _filter(fingerprint_key=b'short')
