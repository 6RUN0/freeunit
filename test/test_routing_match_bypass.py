"""Pin route rules whose result a client can flip by the shape of its input.

Strict xfails flag differences between the expected deny policy and route
matching semantics. An XPASS requires reviewing the expectation.
"""

import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import unit_run, unit_stop
from unit.applications.lang.python import ApplicationPython
from unit.option import option
from unit.status import Status

prerequisites = {'modules': {'python': 'any'}}

client = ApplicationPython()

INVALID_UTF8_POLICY_PATH = 'settings/http/route_regex_invalid_utf8'

REGEX_TWIN_INVALID_CASES = [
    ({"uri": "~^/[а-я]+/admin/"}, '/%D1%80/admin/x%FF'),
    ({"uri": "~^/\\p{Cyrillic}+/admin/"}, '/%D0%BF/admin/x%FF'),
    ({"uri": "~(?i)^/админ/"}, '/%D0%90%D0%94%D0%9C%D0%98%D0%9D/x%FF'),
    ({"arguments": {"n": "~^[а-я]+-admin"}}, '/?n=%D1%80-admin%FF'),
]


def configure_routes(routes):
    assert 'success' in client.conf(
        {
            "listeners": {"*:8080": {"pass": "routes"}},
            "routes": routes,
            "applications": {},
        }
    )


def configure_deny(match, status=403):
    """Answer status to requests that match, 200 to the rest."""
    configure_routes(
        [
            {"match": match, "action": {"return": status}},
            {"action": {"return": 200}},
        ]
    )


def configure_policy_deny(match, policy, status=403):
    """Configure a deny route and the invalid UTF-8 regex policy together."""
    assert 'success' in client.conf(
        {
            "settings": {"http": {"route_regex_invalid_utf8": policy}},
            "listeners": {"*:8080": {"pass": "routes"}},
            "routes": [
                {"match": match, "action": {"return": status}},
                {"action": {"return": 200}},
            ],
            "applications": {},
        }
    )


def assert_invalid_update(path, value, error_path, reason):
    """A validation error must be HTTP 400, not a failed apply or a 404."""
    args = client._get_args(f'/config/{path}', json.dumps(value))
    response = client.put(**args)
    assert response['status'] == 400
    error = json.loads(response['body'])
    assert error['location']['path'] == f'/{error_path}'
    assert reason in error['detail']


def assert_bytes_policy():
    """Check that the policy is stored, not just inferred from the default."""
    response = client.get(**client._get_args(f'/config/{INVALID_UTF8_POLICY_PATH}'))
    assert response['status'] == 200
    assert json.loads(response['body']) == 'bytes'


def assert_reject_policy_requires_unicode_regex():
    """Require bytes compatibility and a precise unsupported-mode error."""
    configure_policy_deny({"uri": "/ok"}, 'bytes')
    assert_invalid_update(
        INVALID_UTF8_POLICY_PATH, 'reject', INVALID_UTF8_POLICY_PATH,
        'requires PCRE2 with Unicode support',
    )
    assert_bytes_policy()
    assert client.get(url='/ok')['status'] == 403


@pytest.fixture
def require_regex_utf(require):
    require({'modules': {'regex': True}})

    # "\\x{43f}" compiles only in UTF mode: PCRE 1 and PCRE2 without
    # Unicode support match bytes and have no byte-mode twin.
    if 'success' not in client.conf(
        [{"match": {"uri": "~^/\\x{43f}$"}, "action": {"return": 200}}],
        'routes',
    ):
        pytest.skip('PCRE 1 or PCRE2 without Unicode support matches bytes')


# --- Byte-mode twin of a UTF-mode regex (7765a6ae) ---
#
# A value that is not valid UTF-8 is matched by a byte-mode twin of the
# pattern, where "[а-я]" is a class of the bytes D0, B0-D1, 8F, "\p{...}"
# matches no byte >= 0x80, and (?i) folds no non-ASCII byte.


@pytest.mark.parametrize(
    'match, url',
    [
        ({"uri": "~^/[а-я]+/admin/"}, '/%D1%80/admin/x'),
        ({"uri": "~^/\\p{Cyrillic}+/admin/"}, '/%D0%BF/admin/x'),
        ({"uri": "~(?i)^/админ/"}, '/%D0%90%D0%94%D0%9C%D0%98%D0%9D/x'),
        ({"arguments": {"n": "~^[а-я]+-admin"}}, '/?n=%D1%80-admin'),
    ],
    ids=['class', 'property', 'caseless', 'argument'],
)
def test_routes_regex_twin_deny_valid(require_regex_utf, match, url):
    configure_deny(match)

    assert client.get(url=url)['status'] == 403, 'valid UTF-8'


@pytest.mark.xfail(
    strict=True,
    reason='an invalid byte switches the value to the byte-mode twin, '
    'whose semantics miss the non-ASCII part of the pattern',
)
@pytest.mark.parametrize(
    'match, url',
    REGEX_TWIN_INVALID_CASES,
    ids=['class', 'property', 'caseless', 'argument'],
)
def test_routes_regex_twin_deny_invalid_byte(require_regex_utf, match, url):
    configure_deny(match)

    assert (
        client.get(url=url)['status'] == 403
    ), 'invalid byte must not bypass the deny rule'


@pytest.mark.parametrize(
    'match, url',
    REGEX_TWIN_INVALID_CASES,
    ids=['class', 'property', 'caseless', 'argument'],
)
def test_routes_regex_twin_invalid_byte_default(require_regex_utf, match, url):
    configure_deny(match)

    assert client.get(url=url)['status'] == 200


@pytest.mark.parametrize(
    'match, url',
    REGEX_TWIN_INVALID_CASES,
    ids=['class', 'property', 'caseless', 'argument'],
)
def test_routes_regex_twin_invalid_byte_bytes(require_regex_utf, match, url):
    configure_policy_deny(match, 'bytes')

    assert client.get(url=url)['status'] == 200


@pytest.mark.parametrize(
    'match, url',
    REGEX_TWIN_INVALID_CASES,
    ids=['class', 'property', 'caseless', 'argument'],
)
def test_routes_regex_twin_invalid_byte_reject(require_regex_utf, match, url):
    configure_policy_deny(match, 'reject')

    assert client.get(url=url)['status'] == 400


@pytest.mark.xfail(
    strict=True,
    reason='an invalid byte in any argument switches the whole query to '
    'the byte-mode twin, which folds no Cyrillic letter',
)
def test_routes_regex_twin_deny_query_other_argument(require_regex_utf):
    configure_deny({"query": "~(?i)админ"})

    assert (
        client.get(url='/?role=%D0%90%D0%94%D0%9C%D0%98%D0%9D')['status']
        == 403
    ), 'valid UTF-8'
    assert (
        client.get(url='/?role=%D0%90%D0%94%D0%9C%D0%98%D0%9D&x=%FF')[
            'status'
        ]
        == 403
    ), 'an invalid byte in another argument must not bypass the rule'


@pytest.mark.parametrize(
    'policy, status',
    [
        pytest.param(None, 200),
        pytest.param('bytes', 200),
        pytest.param('reject', 400),
    ],
)
def test_routes_regex_query_invalid_byte_policy(require_regex_utf, policy, status):
    match = {"query": "~(?i)админ"}
    if policy is None:
        configure_deny(match)
    else:
        configure_policy_deny(match, policy)

    response = client.get(
        url='/?role=%D0%90%D0%94%D0%9C%D0%98%D0%9D&x=%FF'
    )
    assert response['status'] == status


def test_routes_regex_negative_invalid_byte_reject(require_regex_utf):
    configure_policy_deny({"uri": "!~^/[а-я]+$"}, 'reject')

    assert client.get(url='/%D1%80%FF')['status'] == 400


def test_routes_regex_header_invalid_byte_reject(require_regex_utf):
    configure_policy_deny({"headers": {"x-value": "~^a.*$"}}, 'reject')

    response = client.http(
        b'GET / HTTP/1.1\r\nHost: localhost\r\nX-Value: a\xff\r\n'
        b'Connection: close\r\n\r\n',
        raw=True,
        encoding='latin-1',
    )
    assert response['status'] == 400


def test_routes_regex_cookie_invalid_byte_reject(require_regex_utf):
    configure_policy_deny({"cookies": {"session": "~^a.*$"}}, 'reject')

    response = client.http(
        b'GET / HTTP/1.1\r\nHost: localhost\r\nCookie: session=a\xff\r\n'
        b'Connection: close\r\n\r\n',
        raw=True,
        encoding='latin-1',
    )
    assert response['status'] == 400


def test_routes_regex_utf_only_invalid_byte_reject(require_regex_utf):
    configure_policy_deny({"uri": "~^/\\x{43f}$"}, 'reject')

    assert client.get(url='/%FF')['status'] == 400


@pytest.mark.parametrize(
    'match, field, headers',
    [
        ({"uri": r"~(?<=\C)a"}, 'uri', {}),
        (
            {"headers": {"X-First": "~a", "X-Second": r"~(?<=\C)a"}},
            'headers/X-Second',
            {'X-First': 'a', 'X-Second': 'ba'},
        ),
    ],
)
def test_routes_regex_byte_only_policy_update(
    require_regex_utf, match, field, headers
):
    """A byte-wide lookbehind cannot run in UTF mode."""
    configure_policy_deny(match, 'bytes')
    assert_invalid_update(
        INVALID_UTF8_POLICY_PATH, 'reject', f'routes/0/match/{field}',
        'UTF-8 route regular expression',
    )
    assert_bytes_policy()
    request_headers = {'Host': 'localhost', 'Connection': 'close', **headers}
    assert client.get(url='/a', headers=request_headers)['status'] == 403


def test_routes_regex_byte_only_route_update(require_regex_utf):
    configure_policy_deny({"uri": "~^/ok$"}, 'reject')
    assert_invalid_update(
        'routes/0/match', {"uri": r"~(?<=\C)a"}, 'routes/0/match/uri',
        'UTF-8 route regular expression',
    )
    assert client.conf_get(INVALID_UTF8_POLICY_PATH) == 'reject'
    assert client.get(url='/ok')['status'] == 403


def test_routes_regex_policy_excludes_mime_types(require_regex_utf, temp_dir):
    """Byte-only filters on response types do not select a route."""
    types = [r"~(?<=\C)ext/plain"]
    Path(temp_dir, 'file.txt').write_text('ok')
    assert 'success' in client.conf(
        {
            "listeners": {"*:8080": {"pass": "routes"}},
            "routes": [{"action": {"share": f"{temp_dir}$uri", "types": types}}],
            "settings": {
                "http": {
                    "route_regex_invalid_utf8": "reject",
                    "compression": {"types": types, "compressors": []},
                }
            },
        }
    )
    assert client.get(url='/file.txt')['status'] == 200


def test_routes_regex_invalid_byte_reject_stops_route_selection(require_regex_utf):
    assert 'success' in client.conf(
        {
            "settings": {"http": {"route_regex_invalid_utf8": "reject"}},
            "listeners": {"*:8080": {"pass": "routes"}},
            "routes": [
                {
                    "match": {"uri": "~^/[а-я]+/admin/"},
                    "action": {"return": 403},
                },
                {"action": {"return": 204}},
            ],
            "applications": {},
        }
    )

    assert client.get(url='/%D1%80/admin/x%FF')['status'] == 400


def test_routes_regex_invalid_byte_reject_skips_unreached_regex(require_regex_utf):
    assert 'success' in client.conf(
        {
            "settings": {"http": {"route_regex_invalid_utf8": "reject"}},
            "listeners": {"*:8080": {"pass": "routes"}},
            "routes": [
                {"match": {"uri": "/public/*"}, "action": {"return": 204}},
                {
                    "match": {"uri": "~^/[а-я]+/admin/"},
                    "action": {"return": 403},
                },
            ],
            "applications": {},
        }
    )

    assert client.get(url='/public/x%FF')['status'] == 204


def test_routes_regex_valid_utf8_reject(require_regex_utf):
    configure_policy_deny({"uri": "~^/[а-я]+/admin/"}, 'reject')

    assert client.get(url='/%D1%80/admin/x')['status'] == 403


def test_routes_regex_invalid_utf8_policy_stored(require_regex_utf):
    configure_policy_deny({"uri": "~^/[а-я]+/admin/"}, 'reject')

    assert client.conf_get(INVALID_UTF8_POLICY_PATH) == 'reject'


def test_routes_regex_invalid_utf8_policy_delete_restores_bytes(require_regex_utf):
    configure_policy_deny({"uri": "~^/[а-я]+/admin/"}, 'reject')
    assert 'success' in client.conf_delete(INVALID_UTF8_POLICY_PATH)

    args = client._get_args(f'/config/{INVALID_UTF8_POLICY_PATH}')
    assert client.get(**args)['status'] == 404
    assert client.get(url='/%D1%80/admin/x%FF')['status'] == 200


def test_routes_regex_invalid_utf8_policy_changes_to_reject(require_regex_utf):
    configure_policy_deny({"uri": "~^/[а-я]+/admin/"}, 'bytes')
    assert 'success' in client.conf('"reject"', INVALID_UTF8_POLICY_PATH)

    assert client.get(url='/%D1%80/admin/x%FF')['status'] == 400


def test_routes_regex_invalid_utf8_policy_changes_to_bytes(require_regex_utf):
    configure_policy_deny({"uri": "~^/[а-я]+/admin/"}, 'reject')
    assert 'success' in client.conf('"bytes"', INVALID_UTF8_POLICY_PATH)

    assert client.get(url='/%D1%80/admin/x%FF')['status'] == 200


@pytest.mark.parametrize('policy', ['drop', True, 1, None])
def test_routes_regex_invalid_utf8_policy_rejects_invalid_value(policy):
    configure_policy_deny({"uri": "/ok"}, 'bytes')
    reason = '"bytes" or "reject"' if policy == 'drop' else 'must be a string'
    assert_invalid_update(
        INVALID_UTF8_POLICY_PATH, policy, INVALID_UTF8_POLICY_PATH, reason
    )
    assert_bytes_policy()
    assert client.get(url='/ok')['status'] == 403


def test_routes_regex_invalid_utf8_policy_failed_update_keeps_bytes(
    require_regex_utf,
):
    configure_policy_deny({"uri": "~^/[а-я]+/admin/"}, 'bytes')
    assert 'error' in client.conf('"drop"', INVALID_UTF8_POLICY_PATH)

    assert client.get(url='/%D1%80/admin/x%FF')['status'] == 200


def test_routes_regex_invalid_utf8_reject_requires_regex():
    response = client.conf(
        [{"match": {"uri": "~^/a$"}, "action": {"return": 200}}],
        'routes',
    )
    if 'success' in response:
        pytest.skip('regex supported')

    assert_reject_policy_requires_unicode_regex()


def test_routes_regex_invalid_utf8_reject_requires_unicode_regex():
    response = client.conf(
        [{"match": {"uri": "~^/\\x{43f}$"}, "action": {"return": 200}}],
        'routes',
    )
    if 'success' in response:
        pytest.skip('Unicode regex supported')

    assert_reject_policy_requires_unicode_regex()


def test_routes_regex_invalid_utf8_policy_updates_keepalive_request(
    require_regex_utf,
):
    configure_policy_deny({"uri": "~^/[а-я]+/admin/"}, 'bytes')
    response, sock = client.get(
        url='/%D1%80/admin/x%FF',
        headers={'Host': 'localhost', 'Connection': 'keep-alive'},
        start=True,
        read_timeout=1,
    )
    assert response['status'] == 200

    assert 'success' in client.conf('"reject"', INVALID_UTF8_POLICY_PATH)

    response = client.get(
        url='/%D1%80/admin/x%FF',
        sock=sock,
        headers={'Host': 'localhost', 'Connection': 'close'},
        read_timeout=5,
    )
    assert response['status'] == 400


@pytest.mark.parametrize(
    'pattern', [r'~(?<=\C)a', '~^/a.*$'], ids=['byte-only', 'utf-compatible']
)
def test_routes_regex_bytes_restart(require_regex_utf, requires_restart, pattern):
    """The stored opt-out must survive restart with either kind of pattern."""
    unit_stop()
    with tempfile.TemporaryDirectory(prefix='unit-state-') as state:
        try:
            unit_run(state_dir=state)
            configure_policy_deny({"uri": pattern}, 'bytes')
            assert client.get(url='/a%FF')['status'] == 403
            assert client.get(url='/b')['status'] == 200
            unit_stop()

            unit_run(state_dir=state)
            assert_bytes_policy()
            assert client.get(url='/a%FF')['status'] == 403
            assert client.get(url='/b')['status'] == 200
        finally:
            unit_stop()


def test_routes_regex_policy_round_trip(require_regex_utf, requires_restart):
    """UNIT_PRE_POLICY_DIR points to a built tree predating the policy."""
    previous = os.environ.get('UNIT_PRE_POLICY_DIR')
    if not previous:
        pytest.skip('requires UNIT_PRE_POLICY_DIR')

    current = option.current_dir
    previous = str(Path(previous).resolve())
    assert previous != current
    settings = {"http": {"route_regex_invalid_utf8": "bytes"}}
    unit_stop()
    with tempfile.TemporaryDirectory(prefix='unit-state-') as state:
        try:
            option.current_dir = previous
            unit_run(state_dir=state)
            assert_invalid_update(
                'settings', settings, 'settings/http',
                'Unknown parameter "route_regex_invalid_utf8"',
            )
            configure_deny({"uri": r"~(?<=\C)a"})
            assert client.get(url='/a%FF')['status'] == 403
            unit_stop()

            option.current_dir = current
            unit_run(state_dir=state)
            assert client.get(url='/a%FF')['status'] == 403
            assert 'success' in client.conf(settings, 'settings')
            assert_bytes_policy()
            args = client._get_args(f'/config/{INVALID_UTF8_POLICY_PATH}')
            assert client.delete(**args)['status'] == 200
            assert client.get(**args)['status'] == 404
            unit_stop()

            option.current_dir = previous
            unit_run(state_dir=state)
            assert client.get(url='/a%FF')['status'] == 403
            assert client.get(url='/b')['status'] == 200
        finally:
            option.current_dir = current
            unit_stop()


def test_routes_regex_reject_restart(
    require_regex_utf, requires_restart, monkeypatch
):
    """Restoring routes before settings must not lose the rejection policy."""
    configure_policy_deny({"uri": "~^/.*$"}, 'reject')
    conf = client.conf_get()
    conf['settings'] = conf.pop('settings')
    unit_stop()
    monkeypatch.setattr(Status, '_check_zeros', lambda: None)
    with tempfile.TemporaryDirectory(prefix='unit-state-') as state:
        (Path(state) / 'conf.json').write_text(json.dumps(conf))
        try:
            unit_run(state_dir=state)
            assert client.conf_get(INVALID_UTF8_POLICY_PATH) == 'reject'
            assert client.get(url='/%FF')['status'] == 400
        finally:
            unit_stop()


def test_routes_regex_reject_concurrent(require_regex_utf, findall):
    """A rejected value must not affect other requests or flood the log."""
    configure_policy_deny({"uri": "~^/.*$"}, 'reject')

    def request(url):
        return ApplicationPython().get(url=url)['status']

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(request, ['/%FF', '/ok'] * 8))
    assert statuses == [400, 403] * 8
    assert not findall(r'pcre2_match\(\) got invalid UTF-8')


def test_routes_regex_reject_preserves_limit_error(require_regex_utf):
    """Only UTF errors become 400, not a match limit on valid input."""
    configure_policy_deny({"headers": {"X-Blah": "~^(.*),(.*)[xy]$"}}, 'reject')
    headers = {'Host': 'localhost', 'X-Blah': ',' * 1500, 'Connection': 'close'}
    assert client.get(headers=headers)['status'] == 500


def test_routes_regex_twin_negated_invalid_byte(require_regex_utf):
    configure_deny({"uri": "!~^/[а-я]+$"})

    assert client.get(url='/%D1%80')['status'] == 200, 'Cyrillic allowed'
    assert client.get(url='/%D1%80%FF')['status'] == 403, 'invalid denied'


# --- Other matchers ---


def test_rewrite_uri_decoded_twice():
    assert 'success' in client.conf(
        {
            "listeners": {"*:8080": {"pass": "routes/main"}},
            "routes": {
                "main": [
                    {
                        "match": {"uri": "/api/*"},
                        "action": {
                            "rewrite": "/v1$uri",
                            "pass": "routes/inner",
                        },
                    },
                    {"action": {"return": 404}},
                ],
                "inner": [
                    {"match": {"uri": "/v1/api/*"}, "action": {"return": 200}},
                    {"action": {"return": 403}},
                ],
            },
            "applications": {},
        }
    )

    assert client.get(url='/api/x')['status'] == 200, 'plain'
    assert (
        client.get(url='/api/%252e%252e/secret')['status'] == 200
    ), 'a rewritten $uri must stay under the matched prefix'


@pytest.mark.parametrize('target', ['admin', ''], ids=['relative', 'empty'])
def test_rewrite_result_without_leading_slash(target):
    configure_routes(
        [
            {"match": {"uri": "/admin*"}, "action": {"return": 403}},
            {
                "match": {"uri": "/go"},
                "action": {"rewrite": "$arg_p", "pass": "routes"},
            },
            {"action": {"return": 200}},
        ]
    )

    assert client.get(url='/go?p=/admin')['status'] == 403, 'absolute'
    assert (
        client.get(url=f'/go?p={target}')['status'] != 200
    ), 'a rewrite result must be an absolute path'


@pytest.mark.parametrize('target', ['../secret/f', '..%2Fsecret%2Ff'])
def test_rewrite_relative_result_share_traversal(temp_dir, target):
    for name in ('www', 'secret'):
        Path(f'{temp_dir}/{name}').mkdir(mode=0o755, exist_ok=True)
        Path(f'{temp_dir}/{name}/f').write_text(name)
        Path(f'{temp_dir}/{name}/f').chmod(0o644)

    configure_routes(
        [
            {
                "match": {"uri": "/s"},
                "action": {"rewrite": "$arg_p", "pass": "routes"},
            },
            {"action": {"share": f'{temp_dir}/www/$uri'}},
        ]
    )

    assert client.get(url='/s?p=/f')['body'] == 'www', 'inside the share'
    assert (
        client.get(url=f'/s?p={target}')['body'] != 'secret'
    ), 'a rewrite result must not leave the share root'


@pytest.mark.xfail(
    strict=True,
    reason='a Unicode host pattern is stored in punycode and a raw UTF-8 '
    'Host is compared as bytes (fd2bbc80), so the deny rule misses it',
)
def test_routes_host_idn_deny_raw_utf8():
    configure_deny({"host": "münchen.example"})

    assert (
        client.get(
            headers={'Host': 'xn--mnchen-3ya.example', 'Connection': 'close'}
        )['status']
        == 403
    ), 'punycode Host'
    assert client.http(
        'GET / HTTP/1.1\r\nHost: münchen.example\r\n'
        'Connection: close\r\n\r\n'.encode(),
        raw=True,
        encoding='latin-1',
    )['status'] in (400, 403), 'raw UTF-8 Host must not bypass the deny rule'


@pytest.mark.xfail(
    strict=True,
    reason='every value of a repeated argument must match, so one more '
    'value turns a deny rule off; inherited NGINX Unit semantics',
)
def test_routes_deny_argument_repeated():
    configure_deny({"arguments": {"debug": "1"}})

    assert client.get(url='/?debug=1')['status'] == 403, 'single'
    assert client.get(url='/?debug=0&debug=1')['status'] == 403, 'repeated'


@pytest.mark.xfail(
    strict=True,
    reason='a rule on an absent header never matches, even a negated one; '
    'inherited NGINX Unit semantics',
)
def test_routes_deny_header_negated_absent():
    configure_deny({"headers": {"Authorization": "!Bearer *"}}, 401)

    assert (
        client.get(
            headers={
                'Host': 'localhost',
                'Authorization': 'Basic x',
                'Connection': 'close',
            }
        )['status']
        == 401
    ), 'wrong scheme'
    assert client.get()['status'] == 401, 'no Authorization header'


def test_routes_regex_query_absent(require):
    require({'modules': {'regex': True}})

    configure_routes(
        [
            {"match": {"query": "!~admin"}, "action": {"return": 200}},
            {"action": {"return": 403}},
        ]
    )

    assert client.get(url='/?a')['status'] == 200, 'query present'
    assert client.get(url='/?admin')['status'] == 403, 'query denied'
    assert client.get(url='/')['status'] == 200, 'no query is not a 500'
