"""Offline tests for the readers that pull a profile out of a page's embedded
state: JSON-LD, Next.js (`__NEXT_DATA__` and the RSC stream), Inertia and Nuxt.
All members here are made up."""
import json

import pytest

from socid_extractor import extract
from socid_extractor.schemes import (
    _http_links, _inertia_object, _ld_owner, _next_object, _nuxt_object, _rsc_object, _url_tail,
)


def ld(*nodes):
    return ''.join(f'<script type="application/ld+json">{json.dumps(n)}</script>' for n in nodes)


def rsc(stream, size=40):
    chunks = [stream[i:i + size] for i in range(0, len(stream), size)]
    return ''.join(f'<script>self.__next_f.push([1,{json.dumps(c)}])</script>' for c in chunks)


PERSON = {'@type': 'Person', 'name': 'Jo Example', 'url': 'https://luma.com/user/jo',
          'sameAs': ['https://x.com/jo', 'jo']}


@pytest.mark.parametrize('nodes', [
    [PERSON],
    [[PERSON]],
    [{'@type': 'ProfilePage', 'mainEntity': PERSON}],
    [{'@graph': [{'@type': 'WebSite', 'name': 'Luma'}, PERSON]}],
    [{'@type': 'ProfilePage', 'mainEntity': {'@type': 'Person', '@id': '#p'}}, PERSON],
])
def test_ld_person_is_found_however_it_is_nested(nodes):
    assert _ld_owner(ld(*nodes))['name'] == 'Jo Example'


def test_ld_person_ignores_the_site_and_broken_blocks():
    assert _ld_owner(ld({'@type': 'Organization', 'name': 'Luma'})) == {}
    assert _ld_owner('<script type="application/ld+json">{oops</script>') == {}


def test_ld_scheme():
    info = extract('images.lumacdn.com ' + ld(PERSON))
    assert info['_extractor'] == 'Luma'
    assert info['username'] == 'jo'
    assert info['fullname'] == 'Jo Example'
    assert info['links'] == "['https://x.com/jo']"


def test_rsc_text_rows_are_measured_in_bytes():
    bio = 'Zoë — ünïcode\nsecond line'
    stream = (f'1:T{len(bio.encode()):x},{bio}'
              '2:["$","div",null,{"user":{"username":"jo","bio":"$1","site":"$undefined","at":"$D2026-01-02"}}]\n')
    assert _rsc_object('username', 'bio')(rsc(stream)) == {
        'username': 'jo', 'bio': bio, 'site': None, 'at': '2026-01-02'}


def test_rsc_without_a_match():
    assert _rsc_object('username')(rsc('1:{"a":1}\n')) == {}
    assert _rsc_object('username')('<html></html>') == {}


def test_next_object():
    page = '<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"user":{"id":1}}}}</script>'
    assert _next_object('pageProps', 'user')(page) == {'id': 1}
    assert _next_object('pageProps', 'nobody', 'user')(page) == {}


def test_inertia_object_in_attribute_and_script():
    state = '{"props":{"user":{"id":1}}}'
    attribute = '<div data-page="%s"></div>' % state.replace('"', '&quot;')
    script = f'<script data-page="app" type="application/json">{state}</script>'
    assert _inertia_object('user')(attribute) == {'id': 1}
    assert _inertia_object('user')(script) == {'id': 1}


def test_nuxt_object_follows_the_index_table():
    table = [['Reactive', 1], {'slug': 2, 'links': 3, 'none': -1}, 'jo', [4], {'url': 5}, 'https://example.org']
    page = f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(table)}</script>'
    assert _nuxt_object('slug', 'links')(page) == {
        'slug': 'jo', 'links': [{'url': 'https://example.org'}], 'none': None}


def test_http_links_and_url_tail():
    assert _http_links('https://a.example', None, '', 'a', 'http://two words', 'https://a.example') == ['https://a.example']
    assert _url_tail('https://a.example/@jo/?x=1') == 'jo'


def test_nexus_mods():
    user = {'memberId': 7, 'name': 'Jo', 'joined': '2020-01-01T00:00:00Z', 'kudos': 1, 'country': 'NL',
            'roles': ['Member'], 'endorsementsGiven': 2, 'avatar': 'https://avatars.nexusmods.com/7/100'}
    info = extract(rsc('1:' + json.dumps({'data': user}) + '\n', size=10**6))
    assert info['uid'] == '7' and info['username'] == 'Jo' and info['country_code'] == 'NL'


def test_payhip():
    info = extract('<meta property="og:url" content="https://payhip.com/jo" /><div class="ap-top-author-details"><h1> Jo </h1>'
                   '<div class="on-the-web-wrapper"><a href="https://x.com/jo"></a></div></div>')
    assert info['username'] == 'jo' and info['links'] == "['https://x.com/jo']"


def test_guns_lol():
    user = {'uid': 7, 'username': 'jo', 'account_created': 1700000000, 'config': {'display_name': 'Jo', 'socials': [
        {'social': 'email', 'value': 'am9AZXhhbXBsZS5vcmc='},
        {'social': 'github', 'value': 'https://github.com/jo-example'},
        {'social': 'instagram', 'value': '@jo.example'}]}}
    info = extract('guns.lol ' + rsc('1:' + json.dumps(user) + '\n', size=10**6))
    assert info['email'] == 'jo@example.org'
    assert info['github_username'] == 'jo-example' and info['instagram_username'] == 'jo.example'
    assert info['links'] == "['https://github.com/jo-example']"
    assert info['created_at'] == '2023-11-14 22:13:20 UTC'


def test_campsite_social_accounts():
    table = [{'campsite': 1, 'user': 4, 'links': 6, 'socialAccounts': 7}, {'_id': 2, 'username': 3}, {'$oid': 3}, 'jo',
             {'first_name': 5}, 'Jo', [], [8, 11], {'type': 9, 'url': 10}, 'email', 'jo@example.org',
             {'type': 12, 'url': 13}, 'instagram', 'https://instagram.com/jo']
    info = extract(f'cdn.campsite.bio <script id="__NUXT_DATA__">{json.dumps(table)}</script>')
    assert info['email'] == 'jo@example.org'
    assert info['links'] == "['https://instagram.com/jo']"


@pytest.mark.parametrize('state, flags', [
    ('initialApolloState', 'savee-cdn.com "followersCount"'),
    ('apolloState', '"ServicePro" "companyNumber"'),
])
def test_apollo_state_without_the_member_is_no_match(state, flags):
    assert extract(f'<script id="__NEXT_DATA__">{{"props":{{"{state}":{{}}}}}}</script> {flags}') == {}
    assert extract(f'<script id="__NEXT_DATA__">{{"props":{{"pageProps":{{"{state}":{{}}}}}}}}</script> {flags}') == {}


def test_hearthis_at_needs_a_profile_page():
    page = ('<meta property="og:site_name" content="hearthis.at"/><meta property="og:url" content="https://hearthis.at/jo/" />'
            '<meta property="og:title" content="%s" /><img src="https://img.hearthis.at/a.jpg">')
    assert extract(page % ' hearthis.at') == {}
    info = extract(page % 'Jo' + '<div itemscope itemtype="https://schema.org/MusicGroup"></div>')
    assert info['username'] == 'jo' and info['fullname'] == 'Jo'
