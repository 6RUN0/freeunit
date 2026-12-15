# -*- coding: utf-8 -*-
"""Pin route rules whose result a client can flip by the shape of its input.

Strict xfails flag differences between the expected deny policy and route
matching semantics. An XPASS requires reviewing the expectation.
"""

from pathlib import Path

import pytest

from unit.applications.lang.python import ApplicationPython

prerequisites = {'modules': {'python': 'any'}}

client = ApplicationPython()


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
    [
        ({"uri": "~^/[а-я]+/admin/"}, '/%D1%80/admin/x%FF'),
        ({"uri": "~^/\\p{Cyrillic}+/admin/"}, '/%D0%BF/admin/x%FF'),
        ({"uri": "~(?i)^/админ/"}, '/%D0%90%D0%94%D0%9C%D0%98%D0%9D/x%FF'),
        ({"arguments": {"n": "~^[а-я]+-admin"}}, '/?n=%D1%80-admin%FF'),
    ],
    ids=['class', 'property', 'caseless', 'argument'],
)
def test_routes_regex_twin_deny_invalid_byte(require_regex_utf, match, url):
    configure_deny(match)

    assert (
        client.get(url=url)['status'] == 403
    ), 'invalid byte must not bypass the deny rule'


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
