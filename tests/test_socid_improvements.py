# -*- coding: utf-8 -*-
"""
Regression and unit-style checks for Maigret / LLM improvement log items.

Each test documents *what* is verified (see docstrings on test functions and assertion comments).
"""
import json

import pytest

from socid_extractor.main import extract, mutate_url
from socid_extractor.postprocessor import Gravatar, StripInvalidGravatarUrls
from socid_extractor.schemes import schemes
from socid_extractor.utils import (
    import_cookiejar,
    imgur_profile_avatar_url, is_bare_gravatar_root_url, is_valid_gravatar_email_hash,
    safe_deep_get, extract_next_data, next_data_page_props,
)


def test_import_cookiejar_reads_cookies_of_every_path(tmp_path):
    jar = tmp_path / 'cookies.txt'
    jar.write_text(
        '# Netscape HTTP Cookie File\n'
        '.example.com\tTRUE\t/accounts\tFALSE\t0\tlang\ten\n'
        '.example.com\tTRUE\t/\tFALSE\t0\tsessionid\tabc\n'
        '.example.org\tTRUE\t/\tFALSE\t0\ttoken\txyz\n'
    )
    assert import_cookiejar(str(jar)) == {'lang': 'en', 'sessionid': 'abc', 'token': 'xyz'}


@pytest.mark.parametrize('paths', [('/', '/accounts'), ('/accounts', '/')])
def test_import_cookiejar_prefers_the_root_path(tmp_path, paths):
    jar = tmp_path / 'cookies.txt'
    jar.write_text('# Netscape HTTP Cookie File\n' + ''.join(
        f'.example.com\tTRUE\t{path}\tFALSE\t0\tsessionid\tvalue of {path}\n' for path in paths
    ))
    assert import_cookiejar(str(jar)) == {'sessionid': 'value of /'}


def test_tiktok_hydration_script_extracts_user_and_stats():
    """
    Verifies the **TikTok** scheme matches `__UNIVERSAL_DATA_FOR_REHYDRATION__` JSON (current web),
    merges `user` + `stats`, and maps ids, nickname, bio, avatar, secUid, and counters.

    **Check:** `tiktok_id`, `tiktok_username`, `fullname`, `bio`, `sec_uid`, `follower_count`,
    `following_count`, `heart_count`, `video_count`, `digg_count`, and `image` are present and
    match the embedded fixture values (legacy `SIGI_STATE` pages remain covered by a separate scheme).
    """
    user_blob = {
        'id': '9001',
        'uniqueId': 'fixtureuser',
        'nickname': 'Fixture Nick',
        'signature': 'Bio line',
        'avatarMedium': 'https://example.cdn/avatar.jpg',
        'verified': False,
        'secret': False,
        'secUid': 'MS4wLjABAAAAfixture',
    }
    stats_blob = {
        'followerCount': 10,
        'followingCount': 20,
        'heartCount': 30,
        'videoCount': 40,
        'diggCount': 50,
    }
    payload = {
        '__DEFAULT_SCOPE__': {
            'webapp.user-detail': {
                'userInfo': {
                    'user': user_blob,
                    'stats': stats_blob,
                }
            }
        }
    }
    html = (
        '<!DOCTYPE html><html><head></head><body>'
        '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'
        + json.dumps(payload)
        + '</script></body></html>'
    )
    info = extract(html)
    assert info.get('tiktok_id') == '9001'
    assert info.get('tiktok_username') == 'fixtureuser'
    assert info.get('fullname') == 'Fixture Nick'
    assert info.get('bio') == 'Bio line'
    assert info.get('sec_uid') == 'MS4wLjABAAAAfixture'
    assert info.get('follower_count') == '10'
    assert info.get('following_count') == '20'
    assert info.get('heart_count') == '30'
    assert info.get('video_count') == '40'
    assert info.get('digg_count') == '50'
    assert info.get('image') == 'https://example.cdn/avatar.jpg'


def test_picsart_api_json_maps_profile_fields():
    """
    Verifies **Picsart API** scheme on a full JSON body: success payloads expose `picsart_id`,
    username, display name, photo URL, and counters.

    **Check:** `flags` match real `api.picsart.com/users/show/{user}.json` responses; numeric id is
    stringified like other fields.
    """
    body = {
        'status': 'success',  # not used as a flag; matching uses remix_score + dashboard_visibility
        'id': 184924161000102,
        'name': 'Adam',
        'username': 'adam',
        'photo': 'https://example.com/p.jpg',
        'status_message': '',
        'followers_count': 3,
        'following_count': 5,
        'likes_count': 0,
        'photos_count': 0,
        'remix_score': 0,
        'dashboard_visibility': False,
        'is_verified': False,
    }
    info = extract(json.dumps(body))
    assert info.get('picsart_username') == 'adam'
    assert info.get('fullname') == 'Adam'
    assert info.get('picsart_id') == '184924161000102'
    assert info.get('image') == 'https://example.com/p.jpg'
    assert info.get('follower_count') == '3'
    assert info.get('following_count') == '5'


def test_imgur_api_adds_canonical_profile_avatar_url():
    """
    Verifies **Imgur API** field `imgur_profile_avatar_url`: stable `https://imgur.com/user/{user}/avatar`
    alongside CDN `avatar_url` (per improvement log).

    **Check:** helper `imgur_profile_avatar_url` matches the same string the scheme emits.
    """
    body = {
        'id': 123,
        'username': 'sardelkin',
        'bio': '',
        'reputation_count': 1,
        'reputation_name': 'Neutral',
        'avatar_url': 'https://i.imgur.com/x.png',
        'created_at': '2010-01-01',
    }
    info = extract(json.dumps(body))
    assert info.get('imgur_username') == 'sardelkin'
    assert info.get('imgur_profile_avatar_url') == imgur_profile_avatar_url('sardelkin')
    assert info.get('imgur_profile_avatar_url') == 'https://imgur.com/user/sardelkin/avatar'


def test_strip_invalid_gravatar_urls_clears_bare_homepage():
    """
    Verifies **StripInvalidGravatarUrls**: values that are only `https://gravatar.com` (no `/avatar/hash`)
    are cleared from `gravatar_url` and `image` so downstream tools do not treat them as images.

    **Check:** bare root URL is detected; valid avatar URLs are untouched.
    """
    assert is_bare_gravatar_root_url('https://gravatar.com') is True
    assert is_bare_gravatar_root_url('https://www.gravatar.com/') is True
    assert is_bare_gravatar_root_url('https://secure.gravatar.com/avatar/abc') is False

    cleared = StripInvalidGravatarUrls(
        {'gravatar_url': 'https://gravatar.com', 'image': 'https://www.gravatar.com'}
    ).process()
    assert cleared.get('gravatar_url') == ''
    assert cleared.get('image') == ''

    untouched = StripInvalidGravatarUrls(
        {'image': 'https://secure.gravatar.com/avatar/' + '0' * 32}
    ).process()
    assert untouched == {}


def test_gravatar_postprocessor_requires_md5_hash():
    """
    Verifies **Gravatar** postprocessor only emits `gravatar_url` / hash fields when the image URL
    contains a valid 32-char hex MD5 in `/avatar/{hash}` (avoids bogus homepage-derived output).

    **Check:** `is_valid_gravatar_email_hash` gates emission; hash helper consistency.
    """
    assert is_valid_gravatar_email_hash('0' * 32) is True
    assert is_valid_gravatar_email_hash('gg' * 16) is False

    good = Gravatar(
        {'username': 'me', 'image': 'https://www.gravatar.com/avatar/' + 'a' * 32 + '?d=retro'}
    ).process()
    assert good.get('gravatar_email_md5_hash') == 'a' * 32
    assert 'gravatar.com' in good.get('gravatar_url', '')

    bad = Gravatar({'username': 'me', 'image': 'https://gravatar.com'}).process()
    assert bad == {}


def test_gravatar_postprocessor_keeps_sha256_whole():
    """
    Verifies **Gravatar** postprocessor reads a 64-char sha256 `/avatar/{hash}` whole, instead of
    taking its first 32 characters and reporting them as an MD5.

    **Check:** a sha256 avatar yields `gravatar_email_sha256_hash` and a profile URL built on the
    full hash; the truncated form 404s on gravatar.com, so half a hash is worse than none.
    """
    sha = 'ab12' * 16
    assert is_valid_gravatar_email_hash(sha) is True

    out = Gravatar({'username': 'me', 'image': 'https://secure.gravatar.com/avatar/' + sha + '?s=150'}).process()
    assert out.get('gravatar_email_sha256_hash') == sha
    assert 'gravatar_email_md5_hash' not in out
    assert out.get('gravatar_url') == 'https://gravatar.com/' + sha


def test_gravatar_postprocessor_is_offline(monkeypatch):
    """
    Verifies **Gravatar** postprocessor emits its fields with the network unavailable: the username
    that is only the avatar hash is dropped, and resolving it is left to the scheme's url_mutations.

    **Check:** `process()` under a patched `socket` raises nothing and returns the documented fields.
    """
    import socket

    def no_network(*args, **kwargs):
        raise AssertionError('the Gravatar postprocessor went to the network')

    monkeypatch.setattr(socket.socket, 'connect', no_network)
    monkeypatch.setattr(socket, 'create_connection', no_network)

    hash32 = 'a' * 32
    # the hash-as-username case is the one that used to call requests.head()
    info = Gravatar({'username': hash32, 'image': 'https://secure.gravatar.com/avatar/' + hash32}).process()

    assert info == {
        'gravatar_url': 'https://gravatar.com/' + hash32,
        'gravatar_email_md5_hash': hash32,
    }


def test_gravatar_avatar_url_mutates_to_the_json_endpoint():
    """
    Verifies the **Gravatar** scheme's url_mutations: an `/avatar/{hash}` URL -- the form the
    `image` field carries -- becomes `https://en.gravatar.com/{hash}.json`, the endpoint that
    returns the username, bio and links; the vanity-name form keeps mutating as before.

    **Check:** `mutate_url` output for an avatar URL, a bare profile URL, and the absence of the
    bogus `en.gravatar.com/avatar.json` a single greedy rule would have produced.
    """
    from socid_extractor.main import mutate_url

    def mutated(url):
        return [u for u, _hdrs in mutate_url(url)]

    hash32 = '5b9c04999233026354268c2ee4237e04'
    assert mutated('https://secure.gravatar.com/avatar/' + hash32) == [
        'https://en.gravatar.com/' + hash32 + '.json']
    assert mutated('https://0.gravatar.com/avatar/' + hash32 + '?s=100') == [
        'https://en.gravatar.com/' + hash32 + '.json']
    assert mutated('https://gravatar.com/inspectorg4dget') == [
        'https://en.gravatar.com/inspectorg4dget.json']

    # Gravatar serves sha256 digests too, and the json endpoint answers to both
    hash64 = '973dfe463ec85785f5f95af5ba3906eedb2d931c24e69824a89ea65dba4e813b'
    assert mutated('https://gravatar.com/avatar/' + hash64) == [
        'https://en.gravatar.com/' + hash64 + '.json']


def test_twitchtracker_embedded_channel_script():
    """TwitchTracker: `window.channel` JS literal with id, login, created_at."""
    html = """<!DOCTYPE html><html><head>
<meta property="og:site_name" content="TwitchTracker">
</head><body>
<script>\n\t\twindow.channel = {\n\t\t\tid: 37402112,\n\t\t\tname: 'shroud',\n\t\t\tcreated_at: '2012-11-03'\n\t\t}\n\t</script>
</body></html>"""
    info = extract(html)
    assert info.get('twitch_channel_id') == '37402112'
    assert info.get('twitch_username') == 'shroud'
    assert info.get('created_at') == '2012-11-03'


def test_chess_com_pub_api_json():
    """Chess.com API: public `/pub/player/{user}` JSON (optional mutate from /member/)."""
    body = (
        '{"avatar":"https://images.chesscomfiles.com/uploads/v1/user/15448422.x.png",'
        '"player_id":15448422,"username":"hikaru","name":"Hikaru Nakamura","title":"GM",'
        '"followers":100,"country":"https://api.chess.com/pub/country/US",'
        '"location":"Florida","last_online":1774140579,"joined":1389043258,'
        '"status":"premium","is_streamer":true,"verified":false,"twitch_url":"https://twitch.tv/gmhikaru"}'
    )
    info = extract(body)
    assert info.get('chess_user_id') == '15448422'
    assert info.get('username') == 'hikaru'
    assert info.get('fullname') == 'Hikaru Nakamura'
    assert info.get('country_code') == 'US'
    assert info.get('follower_count') == '100'
    assert info.get('is_verified') == 'False'
    assert info.get('created_at')
    assert info.get('latest_activity_at')


def test_codewars_api_json():
    """Codewars API: public `/api/v1/users/{user}` JSON (real live response for `soxoj`).

    **Check:** `uid` (hex id), `username`, `honor`, `leaderboard_position`, `rank`,
    `rank_score`, `languages` (sorted keys of `ranks.languages`), and
    `challenges_completed` are extracted. The real API returns no avatar or join date,
    so the scheme must not invent those fields.
    """
    body = (
        '{"id":"59c27ad8aeb28451ce0000d2","username":"soxoj","name":"","honor":149,'
        '"clan":"","leaderboardPosition":631632,"skills":[],'
        '"ranks":{"overall":{"rank":-6,"name":"6 kyu","color":"yellow","score":135},'
        '"languages":{"python":{"rank":-6,"name":"6 kyu","color":"yellow","score":135}}},'
        '"codeChallenges":{"totalAuthored":0,"totalCompleted":12}}'
    )
    info = extract(body)
    assert info.get('uid') == '59c27ad8aeb28451ce0000d2'
    assert info.get('username') == 'soxoj'
    assert info.get('fullname') is None  # empty `name` must not become an empty fullname
    assert info.get('honor') == '149'
    assert info.get('leaderboard_position') == '631632'
    assert info.get('rank') == '6 kyu'
    assert info.get('rank_score') == '135'
    assert info.get('languages') == "['python']"
    assert info.get('challenges_completed') == '12'
    assert 'image' not in info  # API has no avatar; scheme must not fabricate one


def test_minds_channel_api_json():
    """Minds API: public `/api/v1/channel/{user}` JSON (real live response for `mark`).

    **Check:** the `{"channel": {...}}` envelope is unwrapped; `uid` (guid), `username`,
    `fullname`, `location` (city), `gender`, `website`, `created_at` (unix→date), a derived
    `image` URL, and `social_links` (values from `social_profiles`) are extracted. Empty
    strings and `website:false` must resolve to absent fields, not blanks.
    """
    body = (
        '{"status":"success","channel":{"guid":"100000000000000063","type":"user",'
        '"time_created":"1348141290","name":"Mark Harding","username":"mark","language":"en",'
        '"icontime":"1771583437","banned":"no","website":"minds.com/mark","briefdescription":"",'
        '"gender":"male","city":"Preston, England, United Kingdom","boostProPlus":false,'
        '"verified":true,"social_profiles":['
        '{"key":"instagram","value":"instagram.com/mark.e.harding"},'
        '{"key":"github","value":"github.com/markharding"}]}}'
    )
    info = extract(body)
    assert info.get('uid') == '100000000000000063'
    assert info.get('username') == 'mark'
    assert info.get('fullname') == 'Mark Harding'
    assert info.get('location') == 'Preston, England, United Kingdom'
    assert info.get('gender') == 'male'
    assert info.get('website') == 'minds.com/mark'
    assert info.get('is_verified') == 'True'
    assert info.get('created_at')  # unix 1348141290 → formatted date
    assert info.get('image') == 'https://www.minds.com/icon/100000000000000063/large/1771583437'
    assert info.get('social_links') == "['instagram.com/mark.e.harding', 'github.com/markharding']"
    assert 'bio' not in info  # empty briefdescription must not become a blank bio


def test_hackernoon_profiles_api_json():
    """HackerNoon API: Firebase `profilesApi/?handle={h}` JSON (real live shape for `natasha`).

    **Check:** the `{"profile": {...}}` envelope is unwrapped; `uid`, `username` (handle),
    `fullname`, `bio`, `email`, `image`, and `social_accounts` (platform:value pairs) are
    extracted. The case-mismatch `{"redirect": {...}}` response must NOT match this scheme.
    """
    body = (
        '{"profile":{"id":"HrzvBX6xNSVZBKImURJl23sRwcQ2",'
        '"avatar":"https://cdn.hackernoon.com/images/avatars/HrzvBX6xNSVZBKImURJl23sRwcQ2.jpg",'
        '"displayName":"Natasha Nel","handle":"natasha","email":"natasha@hackernoon.com",'
        '"bio":"VP of Growth Marketing","allowSubscribers":true,'
        '"socialMedia":{"github":"hackernoon","twitter":"natashanoon",'
        '"instagram":"https://www.instagram.com/hackernoon/?hl=en"}},'
        '"profileStories":[],"annotations":[]}'
    )
    info = extract(body)
    assert info.get('uid') == 'HrzvBX6xNSVZBKImURJl23sRwcQ2'
    assert info.get('username') == 'natasha'
    assert info.get('fullname') == 'Natasha Nel'
    assert info.get('bio') == 'VP of Growth Marketing'
    assert info.get('email') == 'natasha@hackernoon.com'
    assert info.get('image') == 'https://cdn.hackernoon.com/images/avatars/HrzvBX6xNSVZBKImURJl23sRwcQ2.jpg'
    assert info.get('social_accounts') == (
        "['github:hackernoon', 'twitter:natashanoon', "
        "'instagram:https://www.instagram.com/hackernoon/?hl=en']"
    )
    # Case-mismatch redirect response must not be parsed as a profile.
    redirect = extract('{"redirect":{"destination":"https://hackernoon.com/u/David","permanent":true}}')
    assert redirect.get('_extractor') != 'HackerNoon API'


def test_polar_org_api_json():
    """Polar API: `/v1/customer-portal/organizations/{slug}` JSON (real live shape, `polarsource`)."""
    body = (
        '{"organization":{"created_at":"2023-04-20T10:01:30.383594Z",'
        '"id":"058c300d-c2b1-4d2c-9aa7-e3644e93140c","name":"Polarsource","slug":"polarsource",'
        '"avatar_url":"https://avatars.githubusercontent.com/u/105373340?v=4",'
        '"bio":"Building a creator platform for developers","company":null,"blog":"https://polar.sh",'
        '"location":"Sweden","twitter_username":"polar_sh","email":"support@polar.sh",'
        '"website":"https://polar.sh","socials":[]}}'
    )
    info = extract(body)
    assert info.get('uid') == '058c300d-c2b1-4d2c-9aa7-e3644e93140c'
    assert info.get('username') == 'polarsource'
    assert info.get('location') == 'Sweden'
    assert info.get('twitter_username') == 'polar_sh'
    assert info.get('email') == 'support@polar.sh'
    assert info.get('github_uid') == '105373340'  # derived from avatar_url → GitHub API crosslink
    assert 'company' not in info  # null company must not appear


def test_thanks_dev_api_json():
    """thanks.dev API: `/v1/profile/gh/{user}` JSON. Shadow profiles (name==`gh/{h}`) drop fullname."""
    real = extract(
        '{"git":{"ghgl":"gh","name":"frontendmasters"},"name":"Frontend Masters",'
        '"bio":"The training platform","resume":null,"url":"https://FrontendMasters.com",'
        '"li":null,"tw":"frontendmasters","dc":null,"bs":null,"isUser":false,"isTdUser":true}'
    )
    assert real.get('github_username') == 'frontendmasters'
    assert real.get('fullname') == 'Frontend Masters'
    assert real.get('twitter_username') == 'frontendmasters'
    assert real.get('website') == 'https://FrontendMasters.com'
    assert real.get('is_thanks_dev_user') == 'True'
    # shadow profile: name is the literal `gh/torvalds` → must not surface as fullname
    shadow = extract(
        '{"git":{"ghgl":"gh","name":"torvalds"},"name":"gh/torvalds","bio":null,"resume":null,'
        '"url":null,"li":null,"tw":null,"dc":null,"bs":null,"isUser":true,"isTdUser":false}'
    )
    assert shadow.get('github_username') == 'torvalds'
    assert 'fullname' not in shadow


def test_matrix_profile_api_json():
    """Matrix federated profile API: displayname + mxc→https avatar transform."""
    info = extract('{"displayname":"Soxoj","avatar_url":"mxc://matrix.org/EpRcnMLuQJfRavlJsqImrAei"}')
    assert info.get('fullname') == 'Soxoj'
    assert info.get('image') == (
        'https://matrix-client.matrix.org/_matrix/client/v1/media/thumbnail/'
        'matrix.org/EpRcnMLuQJfRavlJsqImrAei?width=512&height=512&method=scale'
    )


def test_substack_public_profile_extended_fields():
    """Substack public profile API: created_at, twitter, and publication crosslinks (real `soxoj`)."""
    body = (
        '{"id":131049184,"handle":"soxoj","name":"Soxoj","bio":"x",'
        '"photo_url":"https://example/a.jpg","profile_set_up_at":"2023-02-24T08:50:43.727Z",'
        '"subscriberCount":"1.4K+","subscriberCountNumber":1400,'
        '"rough_num_free_subscribers":"Thousands","bestseller_tier":null,'
        '"twitterAccount":{"screen_name":"Sox0j","twitter_id":"1031199669488177153"},'
        '"publicationUsers":[{"publication":{"subdomain":"soxoj","name":"Soxoj on Substack",'
        '"hero_text":"OSINT mindset, methods, and tools"}}]}'
    )
    info = extract(body)
    assert info.get('username') == 'soxoj'
    assert info.get('follower_count') == '1400'
    assert info.get('substack_follower_range') == 'Thousands'
    assert info.get('created_at') == '2023-02-24T08:50:43.727Z'
    assert info.get('twitter_username') == 'Sox0j'
    assert info.get('twitter_id') == '1031199669488177153'
    assert info.get('publication_subdomain') == 'soxoj'
    assert info.get('publication_name') == 'Soxoj on Substack'
    assert info.get('publication_bio') == 'OSINT mindset, methods, and tools'


def test_substack_hidden_subscriber_count():
    """Substack public profile API: a profile that hides its count still reports a bucket."""
    # Substack answers "See subscribers" and a zero rather than omitting the fields,
    # so a profile with a hidden count must not come back claiming zero readers
    body = (
        '{"id":12009663,"handle":"astralcodexten","name":"Scott Alexander",'
        '"subscriberCount":null,"subscriberCountString":"See subscribers",'
        '"subscriberCountNumber":0,"rough_num_free_subscribers":"Tens of thousands",'
        '"bestseller_tier":1000,"profile_set_up_at":"2020-01-21T00:00:00.000Z"}'
    )
    info = extract(body)
    assert info.get('username') == 'astralcodexten'
    assert 'follower_count' not in info
    assert info.get('substack_follower_range') == 'Tens of thousands'
    assert info.get('bestseller_tier') == '1000'


def test_youtube_ytinitialdata_about_and_socials():
    """YouTube ytInitialData (moved from plugin): channel metadata + redirect-derived social
    usernames + aboutChannelViewModel fields (country/joined/subscriber/views/videos).

    **Check:** the scheme that wins is the merged main-repo `YouTube ytInitialData` (not a
    shadowed duplicate), an instagram redirect URL resolves to a handle, and the about-panel
    string fields land on `location`, `created_at`, `follower_count`, `views_count`, `videos_count`.
    """
    yt = {
        'metadata': {'channelMetadataRenderer': {
            'externalId': 'UCX6OQ3DkcsbYNE6H8uQQuVA',
            'title': 'MrBeast',
            'description': 'SUBSCRIBE FOR A COOKIE!',
            'vanityChannelUrl': 'http://www.youtube.com/@MrBeast',
            'avatar': {'thumbnails': [{'url': 'https://yt3.ggpht.com/av.jpg'}]},
            'isFamilySafe': True,
            'facebookProfileId': 'MrBeast6000',  # non-numeric → facebook_username, not facebook_id
        }},
        'onResponseReceivedEndpoints': [{'panel': {'aboutChannelViewModel': {
            'country': 'United States',
            'joinedDateText': {'content': 'Joined Feb 19, 2012'},
            'subscriberCountText': '508M subscribers',
            'viewCountText': '133,717,699,032 views',
            'videoCountText': '993 videos',
        }}}],
        'redirectLink': 'https://www.youtube.com/redirect?q=https%3A%2F%2Fwww.instagram.com%2Fmrbeast%2F',
    }
    html = 'var ytInitialData = ' + json.dumps(yt) + ';</script>'
    info = extract(html)
    assert info.get('_extractor') == 'YouTube ytInitialData'
    assert info.get('youtube_channel_id') == 'UCX6OQ3DkcsbYNE6H8uQQuVA'
    assert info.get('fullname') == 'MrBeast'
    assert info.get('location') == 'United States'
    # "Joined Feb 19, 2012" → strip prefix → a date postprocessor normalises it to ISO.
    assert info.get('created_at') == '2012-02-19 00:00:00 UTC'
    assert info.get('follower_count') == '508M subscribers'
    assert info.get('views_count') == '133,717,699,032 views'
    assert info.get('videos_count') == '993 videos'
    assert info.get('instagram_username') == 'mrbeast'  # decoded from youtube.com/redirect?q=
    assert info.get('facebook_username') == 'MrBeast6000'
    assert 'facebook_id' not in info  # non-numeric profile id must not become facebook_id


def test_roblox_user_api_json():
    """Roblox GET /v1/users/{id} envelope."""
    body = (
        '{"description":"x","created":"2006-02-27T21:06:40.3Z","isBanned":false,'
        '"externalAppDisplayName":null,"hasVerifiedBadge":true,"id":1,'
        '"name":"Roblox","displayName":"Roblox"}'
    )
    info = extract(body)
    assert info.get('roblox_user_id') == '1'
    assert info.get('username') == 'Roblox'
    assert info.get('is_verified') == 'True'


def test_roblox_username_lookup_api_json():
    """Roblox POST /v1/usernames/users first user object."""
    body = (
        '{"data":[{"requestedUsername":"Roblox","hasVerifiedBadge":true,"id":1,'
        '"name":"Roblox","displayName":"Roblox"}]}'
    )
    info = extract(body)
    assert info.get('roblox_user_id') == '1'
    assert info.get('username') == 'Roblox'


def test_myanimelist_profile_regex():
    """MAL profile: numeric uid from analytics param + username from og:url."""
    html = """<!DOCTYPE html><html><head>
<meta property="og:url" content="https://myanimelist.net/profile/Xinil">
</head><body>
<div class="user-profile">
<a href="#" data-ga-click-param="uid:1" title="msg"><i></i></a>
</div></body></html>"""
    info = extract(html)
    assert info.get('mal_username') == 'Xinil'
    assert info.get('mal_uid') == '1'


def test_xvideos_profile_full():
    """XVideos profile: extract user id, username, display name, gender, country, subscribers, signed up."""
    html = (
        '<html lang="en" class="xv-responsive"><body>'
        '<a href="https://www.xvideos.com/profiles/soxoj">p</a>'
        '<script>"id_user":613639497,"username":"soxoj","display":"Soxoj","profile_picture_small":"","profile_picture":"","sex":"Man","url":"/profiles/soxoj"</script>'
        '<div class="col-sm-4 col-xs-12 pfinfo-col" id="pfinfo-col-col1">'
        '<p id="pinfo-sex"><strong>Gender:</strong> <span>Man</span></p>'
        '<p id="pinfo-country"><strong>Country:</strong> <span>Honduras</span></p>'
        '<p id="pinfo-profile-hits"><strong>Profile hits:</strong> <span>1,768</span></p>'
        '<p id="pinfo-subscribers"><strong>Subscribers:</strong> <span>4</span></p>'
        '<p id="pinfo-signedup"><strong>Signed up:</strong> <span>July 16, 2022 (1,354 days ago)</span></p>'
        '</div></body></html>'
    )
    info = extract(html)
    assert info.get('uid') == '613639497'
    assert info.get('username') == 'soxoj'
    assert info.get('fullname') == 'Soxoj'
    assert info.get('gender') == 'Man'
    assert info.get('country') == 'Honduras'
    assert info.get('profile_hits') == '1,768'
    assert info.get('follower_count') == '4'
    assert info.get('created_at') == '2022-07-16 00:00:00 UTC'


def test_lnk_bio_next_data_fixture():
    """lnk.bio-style __NEXT_DATA__ with pageProps.profile (fixture; live HTML may differ)."""
    next_data = {
        'props': {
            'pageProps': {
                'profile': {
                    'username': 'fixture',
                    'displayName': 'Fixture User',
                    'bio': 'Hello',
                    'avatar': 'https://example.com/a.png',
                    'links': [{'title': 'Site', 'url': 'https://example.org'}],
                }
            }
        }
    }
    html = (
        '<!DOCTYPE html><html><head><title>lnk.bio</title></head><body>'
        '<link rel="canonical" href="https://lnk.bio/fixture" />'
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data)
        + '</script>mention lnk.bio in body for flags</body></html>'
    )
    info = extract(html)
    assert info.get('username') == 'fixture'
    assert info.get('fullname') == 'Fixture User'
    assert 'example.org' in info.get('links', '')


def test_buzzfeed_next_data_extraction():
    """
    Verifies the **BuzzFeed** scheme matches pages containing `buzzfeed.com`
    and `__NEXT_DATA__`, extracts user profile fields from the embedded JSON,
    and correctly constructs image URLs.

    **Check:** `uuid`, `id`, `fullname`, `username`, `bio`, `posts_count`,
    `is_community_user`, `is_deleted`, `image`, and `social_links` are present.
    """
    next_data = {
        'props': {
            'pageProps': {
                'user_uuid': 'abc-123-def',
                'user': {
                    'id': 99999,
                    'displayName': 'TestUser',
                    'username': 'testuser',
                    'bio': 'Hello world',
                    'memberSince': 1261100829,
                    'isCommunityUser': True,
                    'deleted': False,
                    'social': [{'name': 'twitter', 'url': 'https://twitter.com/test'}],
                    'image': '/static/user_images/test.jpg',
                    'headerImage': '/static/enhanced/test_wide.jpg',
                },
                'buzz_count': 5,
            }
        },
        'page': '/[username]',
        'query': {'username': 'testuser'},
        'buildId': 'fixture123',
    }
    html = (
        '<!DOCTYPE html><html><head>'
        '<link rel="canonical" href="https://www.buzzfeed.com/testuser">'
        '</head><body>'
        '<div>Content from buzzfeed.com</div>'
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data)
        + '</script></body></html>'
    )
    info = extract(html)
    assert info.get('uuid') == 'abc-123-def'
    assert info.get('id') == '99999'
    assert info.get('fullname') == 'TestUser'
    assert info.get('username') == 'testuser'
    assert info.get('bio') == 'Hello world'
    assert info.get('posts_count') == '5'
    assert info.get('is_community_user') == 'True'
    assert info.get('is_deleted') == 'False'
    assert 'buzzfeed-static' in info.get('image', '')
    assert 'twitter.com/test' in info.get('social_links', '')


def test_fandom_mediawiki_api_json():
    """Fandom MediaWiki API: extract userid and canonical username from user query response."""
    body = json.dumps({
        "batchcomplete": "",
        "query": {
            "users": [
                {"userid": 22693, "name": "Red"}
            ]
        }
    })
    info = extract(body)
    assert info.get('uid') == '22693'
    assert info.get('username') == 'Red'


def test_fandom_mediawiki_api_missing_user():
    """Fandom MediaWiki API: missing user has no userid — scheme should still match but yield empty uid."""
    body = json.dumps({
        "batchcomplete": "",
        "query": {
            "users": [
                {"name": "NonexistentUser12345", "missing": ""}
            ]
        }
    })
    info = extract(body)
    # missing user has no userid → uid should be absent or empty
    assert info.get('username') == 'NonexistentUser12345'
    assert not info.get('uid')


def test_substack_public_profile_api_json():
    """Substack public profile API: extract user fields from JSON response."""
    body = json.dumps({
        "id": 188506911,
        "name": "Philip",
        "handle": "user23",
        "photo_url": "https://substack-post-media.s3.amazonaws.com/photo.jpg",
        "bio": "Been Internettin' since 1997",
        "profile_set_up_at": "2023-12-11T03:04:51.141Z",
    })
    info = extract(body)
    assert info.get('uid') == '188506911'
    assert info.get('username') == 'user23'
    assert info.get('fullname') == 'Philip'
    assert info.get('bio') == "Been Internettin' since 1997"
    assert 'substack-post-media' in info.get('image', '')


def test_hashnode_graphql_api_json():
    """hashnode GraphQL API: extract username and fullname from GraphQL response."""
    body = json.dumps({
        "data": {
            "user": {
                "name": "Melwin D'Almeida",
                "username": "melwinalm",
                "tagline": "Cloud enthusiast",
                "dateJoined": "2018-02-18T15:24:29.694Z",
                "socialMediaLinks": {
                    "twitter": "https://twitter.com/melwinalm",
                    "github": "",
                    "linkedin": None,
                    "website": ""
                }
            }
        }
    })
    info = extract(body)
    assert info.get('username') == 'melwinalm'
    assert info.get('fullname') == "Melwin D'Almeida"
    assert info.get('bio') == 'Cloud enthusiast'
    assert info.get('created_at') == '2018-02-18T15:24:29.694Z'
    assert info.get('twitter_username') == 'melwinalm'


def test_hashnode_graphql_api_null_user():
    """hashnode GraphQL API: null user (unclaimed) should yield empty result."""
    body = json.dumps({
        "data": {
            "user": None,
            "dateJoined": None,
            "socialMediaLinks": None
        }
    })
    info = extract(body)
    assert not info.get('username')
    assert not info.get('fullname')


def test_rarible_api_json():
    """Rarible API: extract user ownership info from marketplace API response."""
    body = json.dumps({
        "createDate": "2020-07-21T15:18:51.758+00:00",
        "id": "blue",
        "owner": "0x0000000000000000000000000000000000000000",
        "ref": "0x65d472172e4933aa4ddb995cf4ca8bef72a46576",
        "type": "USER",
        "version": 0,
    })
    info = extract(body)
    assert info.get('rarible_id') == 'blue'
    assert info.get('rarible_owner') == '0x0000000000000000000000000000000000000000'
    assert info.get('rarible_ref') == '0x65d472172e4933aa4ddb995cf4ca8bef72a46576'
    assert info.get('rarible_type') == 'USER'
    assert info.get('created_at') == '2020-07-21T15:18:51.758+00:00'


def test_cssbattle_next_data_fixture():
    """CSSBattle: extract player stats from __NEXT_DATA__ embedded JSON."""
    next_data = {
        "props": {
            "pageProps": {
                "player": {
                    "id": "8wBrf63WLOOv8JuCeknfYk7t94B3",
                    "username": "beo",
                    "gamesPlayed": 55,
                    "score": 1234.56,
                }
            }
        }
    }
    html = (
        '<!DOCTYPE html><html><head><title>CSSBattle</title></head><body>'
        '<link rel="canonical" href="https://cssbattle.dev/player/beo" />'
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data)
        + '</script>cssbattle.dev footer</body></html>'
    )
    info = extract(html)
    assert info.get('cssbattle_id') == '8wBrf63WLOOv8JuCeknfYk7t94B3'
    assert info.get('cssbattle_username') == 'beo'
    assert info.get('cssbattle_games_played') == '55'
    assert info.get('cssbattle_score') == '1234.56'


def test_max_ru_sveltekit_profile():
    """Max (max.ru): extract channel info from SvelteKit hydration JS object."""
    html = (
        '<!DOCTYPE html><html><head></head><body>'
        '<script>__sveltekit_start({data:[null,{type:"data",data:'
        '{channel:{title:"Ирина Волк",description:"Канал генерал-лейтенанта",'
        'icon:"https://i.oneme.ru/i?r=abc123",participantsCount:15599}}'
        ',uses:{url:1}},null]})</script>'
        '</body></html>'
    )
    info = extract(html)
    assert info.get('max_title') == 'Ирина Волк'
    assert info.get('max_description') == 'Канал генерал-лейтенанта'
    assert 'oneme.ru' in info.get('max_icon', '')
    assert info.get('max_participants_count') == '15599'


def test_periscope_profile_extraction():
    """Periscope (pscp.tv): extract user profile fields from data-store JSON."""
    user_data = {
        'id': 'abc123XYZ',
        'created_at': '2016-04-10T18:22:05.411012300+00:00',
        'username': 'Polina_Zograf',
        'display_name': '🌸',
        'description': 'Travel blogger',
        'n_followers': 1200,
        'n_following': 85,
        'n_hearts': 54320,
        'n_broadcasts': 42,
        'is_beta_user': False,
        'is_employee': False,
        'isVerified': False,
        'is_twitter_verified': True,
        'twitterUserId': '78901234',
        'twitter_screen_name': 'polina_z',
        'profile_image_urls': [
            {'url': 'https://pbs.twimg.com/profile_images/123/photo.jpg', 'width': 128, 'height': 128}
        ],
    }
    data_store = {
        'canonicalPeriscopeUrl': 'https://www.pscp.tv/Polina_Zograf',
        'UserCache': {
            'users': {
                'abc123XYZ': {
                    'user': user_data
                }
            }
        },
    }
    escaped = json.dumps(data_store).replace('"', '&quot;')
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:site_name" content="Periscope"/>'
        '<link rel="alternate" href="pscp://user/abc123XYZ"/>'
        '</head><body>'
        '<div data-store="' + escaped + '"><div id="PageView">'
        '<div>page content</div>'
        '</div></div></body></html>'
    )
    info = extract(html)
    assert info.get('id') == 'abc123XYZ'
    assert info.get('periscope_username') == 'Polina_Zograf'
    assert info.get('fullname') == '🌸'
    assert info.get('bio') == 'Travel blogger'
    assert info.get('image') == 'https://pbs.twimg.com/profile_images/123/photo.jpg'
    assert info.get('follower_count') == '1200'
    assert info.get('following_count') == '85'
    assert info.get('hearts_count') == '54320'
    assert info.get('broadcasts_count') == '42'
    assert info.get('is_beta_user') == 'False'
    assert info.get('is_employee') == 'False'
    assert info.get('is_verified') == 'False'
    assert info.get('is_twitter_verified') == 'True'
    assert info.get('twitter_uid') == '78901234'
    assert info.get('twitter_screen_name') == 'polina_z'
    assert info.get('created_at') == '2016-04-10T18:22:05.411012300+00:00'


def test_bluesky_api_json():
    """Bluesky API: extract profile fields from public AT Protocol API response."""
    body = json.dumps({
        "did": "did:plc:oky5czdrnfjpqslsw2a5iclo",
        "handle": "jay.bsky.team",
        "displayName": "Jay",
        "description": "Building the AT Protocol",
        "avatar": "https://cdn.bsky.app/img/avatar/plain/did:plc:oky5czdrnfjpqslsw2a5iclo/photo.jpg",
        "banner": "https://cdn.bsky.app/img/banner/plain/did:plc:oky5czdrnfjpqslsw2a5iclo/banner.jpg",
        "followersCount": 50000,
        "followsCount": 200,
        "postsCount": 1500,
        "createdAt": "2022-11-17T06:31:40.296Z",
        "labels": [],
    })
    info = extract(body)
    assert info.get('uid') == 'did:plc:oky5czdrnfjpqslsw2a5iclo'
    assert info.get('username') == 'jay.bsky.team'  # custom domain, no .bsky.social suffix
    assert info.get('fullname') == 'Jay'
    assert info.get('bio') == 'Building the AT Protocol'
    assert 'cdn.bsky.app' in info.get('image', '')
    assert info.get('follower_count') == '50000'
    assert info.get('following_count') == '200'
    assert info.get('posts_count') == '1500'
    assert info.get('created_at') == '2022-11-17T06:31:40.296Z'


def test_bluesky_api_strips_bsky_social_suffix():
    """Bluesky API: .bsky.social suffix is stripped from handle."""
    body = json.dumps({
        "did": "did:plc:abc123",
        "handle": "alice.bsky.social",
        "displayName": "Alice",
        "followersCount": 10,
        "followsCount": 5,
        "postsCount": 1,
    })
    info = extract(body)
    assert info.get('username') == 'alice'


def test_scratch_api_json():
    """Scratch API: extract user profile from scratch.mit.edu API response."""
    body = json.dumps({
        "id": 1882674,
        "username": "griffpatch",
        "scratchteam": False,
        "history": {"joined": "2012-11-20T16:43:15.000Z"},
        "profile": {
            "id": None,
            "images": {"90x90": "https://cdn2.scratch.mit.edu/get_image/user/1882674_90x90.png"},
            "status": "I make games!",
            "bio": "Hi, I'm griffpatch. I love coding in Scratch!",
            "country": "United Kingdom",
        },
    })
    info = extract(body)
    assert info.get('uid') == '1882674'
    assert info.get('username') == 'griffpatch'
    assert info.get('bio') == "Hi, I'm griffpatch. I love coding in Scratch!"
    assert info.get('status') == 'I make games!'
    assert info.get('country') == 'United Kingdom'
    assert 'scratch.mit.edu' in info.get('image', '')
    assert info.get('created_at') == '2012-11-20T16:43:15.000Z'
    assert info.get('is_scratchteam') == 'False'


def test_mediawiki_api_json():
    """MediaWiki API: extract user info from a users query with editcount."""
    body = json.dumps({
        "batchcomplete": "",
        "query": {
            "users": [{
                "userid": 24920566,
                "name": "Example",
                "editcount": 42,
                "registration": "2015-04-24T07:00:51Z",
                "gender": "male",
            }]
        }
    })
    info = extract(body)
    assert info.get('uid') == '24920566'
    assert info.get('username') == 'Example'
    assert info.get('edit_count') == '42'
    assert info.get('created_at') == '2015-04-24T07:00:51Z'
    assert info.get('gender') == 'male'


def test_dailymotion_api_json():
    """DailyMotion API: extract user profile from API response."""
    body = json.dumps({
        "id": "x23k8rz",
        "username": "cnn",
        "screenname": "CNN",
        "description": "CNN breaking news",
        "avatar_720_url": "https://s2.dmcdn.net/d/5000002HraHpp/720x720",
        "cover_250_url": "https://s2.dmcdn.net/d/cover/250",
        "followers_total": 150000,
        "following_total": 50,
        "videos_total": 3200,
        "country": "US",
        "created_time": 1518206261,
        "verified": True,
        "url": "https://www.dailymotion.com/cnn",
    })
    info = extract(body)
    assert info.get('uid') == 'x23k8rz'
    assert info.get('username') == 'cnn'
    assert info.get('fullname') == 'CNN'
    assert info.get('bio') == 'CNN breaking news'
    assert 'dmcdn.net' in info.get('image', '')
    assert info.get('follower_count') == '150000'
    assert info.get('videos_count') == '3200'
    assert info.get('country') == 'US'
    assert info.get('is_verified') == 'True'


def test_slideshare_next_data_user():
    """SlideShare: extract user from __NEXT_DATA__ embedded JSON."""
    next_data = {
        "props": {
            "pageProps": {
                "user": {
                    "id": 133494799,
                    "name": "Reed Hastings",
                    "login": "ReedHastings",
                    "photo": "https://public.slidesharecdn.com/v2/images/profile-picture.png",
                    "description": "Co-founder of Netflix",
                    "slideshowCount": 12,
                    "followersCount": 500,
                    "followingCount": 10,
                    "city": "San Francisco",
                    "country": "US",
                    "organization": "Netflix",
                    "occupation": "CEO",
                    "url": "https://netflix.com",
                    "suspended": False,
                    "isOrganization": False,
                }
            }
        }
    }
    html = (
        '<!DOCTYPE html><html><head></head><body>'
        '<link rel="stylesheet" href="https://public.slidesharecdn.com/v2/css/main.css">'
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data)
        + '</script></body></html>'
    )
    info = extract(html)
    assert info.get('uid') == '133494799'
    assert info.get('fullname') == 'Reed Hastings'
    assert info.get('username') == 'ReedHastings'
    assert info.get('bio') == 'Co-founder of Netflix'
    assert info.get('slideshow_count') == '12'
    assert info.get('follower_count') == '500'
    assert info.get('organization') == 'Netflix'
    assert info.get('website') == 'https://netflix.com'
    assert info.get('is_suspended') == 'False'


def test_wordpress_org_profile():
    """WordPress.org Profile: extract username and fullname from og:title meta tag."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:title" content="WordPress (@wordpress) - WordPress user profile">'
        '<meta property="og:image" content="https://www.gravatar.com/avatar/834ffe?s=1024">'
        '<li id="user-member-since"><div>Member Since</div></li>'
        '<link rel="canonical" href="https://profiles.wordpress.org/wordpress/">'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('fullname') == 'WordPress'
    assert info.get('username') == 'wordpress'
    assert 'gravatar.com' in info.get('image', '')


def test_weebly_js_vars():
    """Weebly: extract user_id and site_id from inline JS variables."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<link rel="stylesheet" href="https://cdn2.editmysite.com/css/main.css">'
        '</head><body>'
        '<script>com_currentSite = "183235046254098859"; com_userID = "125320777";</script>'
        '</body></html>'
    )
    info = extract(html)
    assert info.get('uid') == '125320777'
    assert info.get('weebly_site_id') == '183235046254098859'


def test_calendly_api_json():
    """Calendly: extract booking profile fields from API JSON response."""
    body = json.dumps({
        "id": 7723,
        "avatar_url": None,
        "description": "Welcome to my scheduling page.",
        "is_landing_page": False,
        "locale": "en",
        "logo_url": None,
        "name": "admin google",
        "organization_uuid": "DFBBGBHGHUHT7RGG",
        "owner_type": "User",
        "owning_user": {"id": 8173, "uuid": "27f70b874abf8cd45edcdb092001661b"},
        "slug": "google",
        "timezone": "America/New_York",
        "unavailability_reason": None,
        "unbranded": False,
    })
    info = extract(body)
    assert info.get('uid') == '7723'
    assert info.get('fullname') == 'admin google'
    assert info.get('username') == 'google'
    assert info.get('bio') == 'Welcome to my scheduling page.'
    assert info.get('owner_uuid') == '27f70b874abf8cd45edcdb092001661b'
    assert info.get('organization_uuid') == 'DFBBGBHGHUHT7RGG'
    assert info.get('timezone') == 'America/New_York'


def test_google_play_developer():
    """Google Play Developer: extract developer name from og:title."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:title" content="Android Apps by Google LLC on Google Play">'
        '<script>AF_initDataCallback({key:"ds:3"});</script>'
        '<link rel="canonical" href="https://play.google.com/store/apps/developer?id=Google+LLC">'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('developer_name') == 'Google LLC'


def test_amazon_author_page():
    """Amazon Author: extract author name, id and store id from inline JSON."""
    html = (
        '<!DOCTYPE html><html><head></head><body>'
        '<div data-a-page-id="stores/author/B000AQ3RBI">'
        '<script>var config = {"widgetType":"AuthorSubHeader","content":{"authorName":"Richard Dawkins"},'
        '"pageContext":{"authorId":"B000AQ3RBI","storeId":"b55aba37-be09-3e56-80fb-da9cda3c406b"'
        ',"pageDescription":"Follow Richard Dawkins"'
        ',"brandLogo":{"image":"https://m.media-amazon.com/images/I/41viH8VtXtL.jpg"}'
        '}};</script>'
        '</body></html>'
    )
    info = extract(html)
    assert info.get('author_name') == 'Richard Dawkins'
    assert info.get('author_id') == 'B000AQ3RBI'
    assert info.get('store_id') == 'b55aba37-be09-3e56-80fb-da9cda3c406b'


def test_stack_overflow_user_init():
    """Stack Overflow: extract userId and accountId from StackExchange.user.init call."""
    html = (
        '<!DOCTYPE html><html><head></head><body>'
        '<script>StackExchange.user.init({ userId: 22656, accountId: 11683 });</script>'
        '</body></html>'
    )
    info = extract(html)
    assert info.get('uid') == '22656'
    assert info.get('stack_exchange_uid') == '11683'


def test_linktree_updated_flags():
    """Linktree: verify updated flags work with current page format."""
    next_data = {
        "props": {
            "pageProps": {
                "account": {
                    "id": 12345,
                    "uuid": "6ba1b72b-4009-11eb-85b8-0a26086d88df",
                    "isActive": True,
                    "tier": "free",
                    "links": [{"url": "https://example.com"}],
                },
                "username": "testuser",
                "profilePictureUrl": "https://ugc.production.linktr.ee/pic.jpg",
                "isProfileVerified": True,
                "description": "My bio",
                "socialLinks": [{"type": "TWITTER", "url": "https://twitter.com/test"}],
            }
        }
    }
    html = (
        '<!DOCTYPE html><html><head></head><body>'
        '<link rel="canonical" href="https://linktr.ee/testuser">'
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data)
        + '</script></body></html>'
    )
    info = extract(html)
    assert info.get('id') == '12345'
    assert info.get('username') == 'testuser'
    assert info.get('is_verified') == 'True'
    assert info.get('bio') == 'My bio'


def test_picsart_facebook_uid_from_photo():
    """Picsart API: extract facebook_uid from graph.facebook.com photo URL."""
    body = {
        'id': 100,
        'name': 'FbUser',
        'username': 'fbuser',
        'photo': 'https://graph.facebook.com/999888777/picture',
        'followers_count': 0,
        'following_count': 0,
        'likes_count': 0,
        'photos_count': 0,
        'remix_score': 0,
        'dashboard_visibility': False,
        'is_verified': False,
    }
    info = extract(json.dumps(body))
    assert info.get('facebook_uid') == '999888777'


def test_picsart_no_facebook_uid_when_no_graph_url():
    """Picsart API: facebook_uid is absent when photo is not a graph.facebook.com URL."""
    body = {
        'id': 101,
        'name': 'NormalUser',
        'username': 'normaluser',
        'photo': 'https://example.com/pic.jpg',
        'followers_count': 0,
        'following_count': 0,
        'likes_count': 0,
        'photos_count': 0,
        'remix_score': 0,
        'dashboard_visibility': False,
        'is_verified': False,
    }
    info = extract(json.dumps(body))
    assert not info.get('facebook_uid')


def test_taplink_profile_extraction():
    """Taplink: extract image, fullname, and username from og meta tags."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:site_name" content="Taplink">'
        '<meta property="og:image" content="https://taplink.st/p/8/a/2/photo.jpg">'
        '<meta property="og:title" content="John Doe at Taplink">'
        '<meta property="og:url" content="https://taplink.cc/johndoe">'
        '</head><body>Welcome at Taplink</body></html>'
    )
    info = extract(html)
    assert info.get('fullname') == 'John Doe'
    assert info.get('username') == 'johndoe'
    assert 'taplink.st' in info.get('image', '')


def test_producthunt_profile_extraction():
    """Product Hunt: extract twitter_username and username from meta tags."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:site_name" content="Product Hunt">'
        '<meta property="og:type" content="profile">'
        '<meta name="twitter:creator" content="@rrhoover">'
        '<meta property="og:url" content="https://www.producthunt.com/@rrhoover">'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('twitter_username') == 'rrhoover'
    assert info.get('username') == 'rrhoover'


def test_threads_profile_extraction():
    """Threads: meta tags for flags matching, info from json extracted from script tag"""
    """Reference page: https://www.threads.com/@zuck"""
    html = r'<meta property="al:android:package" content="com.instagram.barcelona"><meta property="og:title" content="Mark Zuckerberg (@zuck) • Threads, Say more">{"require":[["ScheduledServerJS","handle",null,[{"__bbox":{"require":[["RelayPrefetchedStreamCache","next",[],["adp_BarcelonaProfilePageDirectQueryRelayPreloader_6a6a63d9180cb2047895700",{"__bbox":{"complete":true,"result":{"data":{"user":{"profile_pic_url":"https:\/\/scontent-fco2-1.cdninstagram.com\/v\/t51.82787-19\/550174606_17925811725103224_8363667901743352243_n.jpg?stp=dst-jpg_s150x150_tt6&efg=eyJ2ZW5jb2RlX3RhZyI6InByb2ZpbGVfcGljLmRqYW5nby4xMDgwLmMyIn0&_nc_ht=scontent-fco2-1.cdninstagram.com&_nc_cat=1&_nc_oc=Q6cZ2gEMkOHv7XIrcuKP2rmVA8iNXre2bDiMGH0Eci0gVMu8JtdfnQUNlPW3MeJsWSKawY8&_nc_ohc=vLH8jAZMCqoQ7kNvwHd8fK9&_nc_gid=PjgEQH13NsOtLYe04DBt4w&edm=APs17CUBAAAA&ccb=7-5&oh=00_AQC1i1A8NvOTFZ8seAvZw-OcQK4K9w8N1EqSO12dxh55Bg&oe=6A7024FE&_nc_sid=10d13b","friendship_status":null,"has_onboarded_to_text_post_app":true,"pk":"63055343223","text_post_app_is_private":false,"username":"zuck","text_post_app_remove_mention_entrypoint":null,"text_app_custom_feeds":null,"gating":null,"follower_count":5682725,"profile_context_facepile_users":null,"text_post_app_public_views":null,"hd_profile_pic_versions":[{"height":320,"url":"https:\/\/scontent-fco2-1.cdninstagram.com\/v\/t51.82787-19\/550174606_17925811725103224_8363667901743352243_n.jpg?stp=dst-jpg_s320x320_tt6&efg=eyJ2ZW5jb2RlX3RhZyI6InByb2ZpbGVfcGljLmRqYW5nby4xMDgwLmMyIn0&_nc_ht=scontent-fco2-1.cdninstagram.com&_nc_cat=1&_nc_oc=Q6cZ2gEMkOHv7XIrcuKP2rmVA8iNXre2bDiMGH0Eci0gVMu8JtdfnQUNlPW3MeJsWSKawY8&_nc_ohc=vLH8jAZMCqoQ7kNvwHd8fK9&_nc_gid=PjgEQH13NsOtLYe04DBt4w&edm=APs17CUBAAAA&ccb=7-5&oh=00_AQAINYp3OxkUL11VXhgfJZ6aK7JN-NrY9HM02Wy6kbmuXw&oe=6A7024FE&_nc_sid=10d13b","width":320},{"height":640,"url":"https:\/\/scontent-fco2-1.cdninstagram.com\/v\/t51.82787-19\/550174606_17925811725103224_8363667901743352243_n.jpg?stp=dst-jpg_s640x640_tt6&efg=eyJ2ZW5jb2RlX3RhZyI6InByb2ZpbGVfcGljLmRqYW5nby4xMDgwLmMyIn0&_nc_ht=scontent-fco2-1.cdninstagram.com&_nc_cat=1&_nc_oc=Q6cZ2gEMkOHv7XIrcuKP2rmVA8iNXre2bDiMGH0Eci0gVMu8JtdfnQUNlPW3MeJsWSKawY8&_nc_ohc=vLH8jAZMCqoQ7kNvwHd8fK9&_nc_gid=PjgEQH13NsOtLYe04DBt4w&edm=APs17CUBAAAA&ccb=7-5&oh=00_AQBNhNuXAjZJ55KPO-_ZpvN2UXEnXQ8Ix3kChz5OMpxwUQ&oe=6A7024FE&_nc_sid=10d13b","width":640}],"is_verified":true,"biography":"Mostly superintelligence and MMA takes","text_app_biography":{"text_fragments":{"fragments":[{"fragment_type":"plaintext","link_fragment":null,"mention_fragment":null,"plaintext":"Mostly superintelligence and MMA takes","inline_sticker_fragment":null,"linkified_web_url":null,"linkified_in_app_url":null,"styling_info":null}]}},"full_name":"Mark Zuckerberg","bio_links":[],"profile_tags":{"edges":[{"node":{"display_name":"AI Threads","name":"aithreads","id":"18399895213044171","is_community":false,"tag_cluster_name":"aithreads"}},{"node":{"display_name":"UFC Threads","name":"ufcthreads","id":"18398478472015746","is_community":false,"tag_cluster_name":"UFCThreads"}},{"node":{"display_name":"AI","name":"ai","id":"18392111818029156","is_community":false,"tag_cluster_name":"AI"}},{"node":{"display_name":"MMA","name":"mma","id":"18400625521011745","is_community":false,"tag_cluster_name":"mma"}},{"node":{"display_name":"memes","name":"memes","id":"18402364270062744","is_community":false,"tag_cluster_name":"memes"}}]},"transparency_label":null,"show_text_post_app_badge":true,"platform_podcast_info":null,"platform_podcast_episode_info":null,"id":"63055343223"}},"extensions":{"is_final":true}},"sequence_number":0}}]],["CometResourceScheduler","registerHighPriHashes",null,[["y9umSZA","1DFRiCY"]]]],"phd2_indexes":":454"}},{"__bbox":null},{"__bbox":null}]]]}'
    
    info = extract(html)
    assert info.get('uid') == '63055343223'
    assert info.get('username') == 'zuck'
    assert info.get('fullname') == 'Mark Zuckerberg'
    assert info.get('bio') == "Mostly superintelligence and MMA takes"
    assert info.get('image', "").startswith('https://scontent')
    assert int(info.get('follower_count', 0)) == 5682725
    assert info.get('is_verified') == 'True'


# ---------------------------------------------------------------------------
# ORCID-keyed academic platforms (ORCID, OpenAlex, arXiv, DBLP, Scholia)
# ---------------------------------------------------------------------------

def test_orcid_api_extracts_profile_and_affiliations():
    """ORCID public API (pub.orcid.org v3): JSON response with `orcid-identifier`
    + `activities-summary` exposes orcid id, name, bio, researcher URLs, keywords,
    country, current employer/role, education school/degree, works count.
    """
    payload = {
        'orcid-identifier': {'path': '0000-0002-9322-3515', 'host': 'orcid.org'},
        'history': {
            'submission-date': {'value': 1407175067347},
            'verified-primary-email': True,
        },
        'person': {
            'name': {
                'given-names': {'value': 'Yoshua'},
                'family-name': {'value': 'Bengio'},
                'credit-name': None,
            },
            'biography': {'content': 'Bio line.'},
            'researcher-urls': {'researcher-url': [
                {'url': {'value': 'http://www.iro.umontreal.ca/~bengioy'}},
            ]},
            'keywords': {'keyword': [{'content': 'deep learning'}, {'content': 'causality'}]},
            'addresses': {'address': [{'country': {'value': 'CA'}}]},
            'emails': {'email': []},
            'other-names': {'other-name': []},
            'external-identifiers': {'external-identifier': [
                {'external-id-type': 'Scopus Author ID', 'external-id-value': '7003958103'},
            ]},
        },
        'activities-summary': {
            'employments': {'affiliation-group': [{'summaries': [{'employment-summary': {
                'organization': {'name': 'Université de Montréal'},
                'role-title': 'Professeur titulaire',
            }}]}]},
            'educations': {'affiliation-group': [{'summaries': [{'education-summary': {
                'organization': {'name': 'McGill University'},
                'role-title': 'PhD',
            }}]}]},
            'works': {'group': [{}, {}, {}]},
        },
    }
    info = extract(json.dumps(payload))
    assert info.get('_extractor') == 'ORCID API'
    assert info.get('orcid') == '0000-0002-9322-3515'
    assert info.get('fullname') == 'Yoshua Bengio'
    assert info.get('bio') == 'Bio line.'
    assert info.get('links') == "['http://www.iro.umontreal.ca/~bengioy']"
    assert info.get('interests') == 'deep learning, causality'
    assert info.get('country_code') == 'CA'
    assert info.get('company') == 'Université de Montréal'
    assert info.get('occupation') == 'Professeur titulaire'
    assert info.get('education_school') == 'McGill University'
    assert info.get('education_degree') == 'PhD'
    assert info.get('posts_count') == '3'
    assert info.get('is_verified') == 'True'
    assert info.get('created_at') == '1407175067347'
    assert "'Scopus Author ID': '7003958103'" in info.get('external_ids', '')


def test_openalex_authors_api_maps_metrics_and_topics():
    """OpenAlex Authors API: `works_count` + `cited_by_count` + `summary_stats`
    flags, mapped to standard fields (posts_count, h_index, ...). ORCID and
    OpenAlex IDs have URL prefixes stripped.
    """
    payload = {
        'id': 'https://openalex.org/A5086198262',
        'orcid': 'https://orcid.org/0000-0002-9322-3515',
        'display_name': 'Yoshua Bengio',
        'display_name_alternatives': ['Y. Bengio', 'Bengio Y.'],
        'works_count': 1279,
        'cited_by_count': 452107,
        'summary_stats': {'h_index': 183, 'i10_index': 709},
        'last_known_institutions': [
            {'display_name': 'Mila', 'country_code': 'CA'},
            {'display_name': 'Université de Montréal', 'country_code': 'CA'},
        ],
        'topics': [
            {'display_name': 'Neural Networks'},
            {'display_name': 'Topic Modeling'},
        ],
        'created_date': '2016-06-24T00:00:00',
        'updated_date': '2026-05-25T12:27:37',
    }
    info = extract(json.dumps(payload))
    assert info.get('_extractor') == 'OpenAlex Authors API'
    assert info.get('orcid') == '0000-0002-9322-3515'
    assert info.get('openalex_id') == 'A5086198262'
    assert info.get('fullname') == 'Yoshua Bengio'
    assert info.get('posts_count') == '1279'
    assert info.get('cited_by_count') == '452107'
    assert info.get('h_index') == '183'
    assert info.get('i10_index') == '709'
    assert info.get('company') == 'Mila'
    assert info.get('country_code') == 'CA'
    assert info.get('institutions') == "['Mila', 'Université de Montréal']"
    assert info.get('interests') == 'Neural Networks, Topic Modeling'


def test_arxiv_author_page_extracts_fullname_and_paper_ids():
    """arXiv author page: `<h1>X's articles on arXiv</h1>` + `/abs/<id>` links."""
    html = (
        '<!DOCTYPE html><html><head><title>X</title></head><body>'
        '<h1 class="arxiv-logo">logo</h1>'
        "<h1>Yoshua Bengio's articles on arXiv</h1>"
        '<dl>'
        '<dt><a href="/abs/2305.14594">arXiv:2305.14594</a></dt>'
        '<dt><a href="/abs/2310.04925">arXiv:2310.04925</a></dt>'
        '<dt><a href="/abs/2305.14594">duplicate</a></dt>'
        '</dl></body></html>'
    )
    info = extract(html)
    assert info.get('_extractor') == 'arXiv author page'
    assert info.get('fullname') == 'Yoshua Bengio'
    assert info.get('arxiv_ids') == "['2305.14594', '2310.04925']"
    assert info.get('posts_count') == '2'


def test_dblp_person_record_xml_extracts_pid_affiliation_awards_links():
    """DBLP XML person record: `<dblpperson name pid n>` + `<note type="affiliation">`
    + `<note type="award">` + `<url>` (only those inside the `<person>` wrapper, not
    the `<r>` per-publication URLs).
    """
    xml = (
        '<?xml version="1.0"?>'
        '<dblpperson name="Yoshua Bengio" pid="56/953" n="1236">'
        '<person key="homepages/56/953">'
        '<author pid="56/953">Yoshua Bengio</author>'
        '<note type="affiliation">University of Montréal, Department of Computer Science</note>'
        '<note label="2018" type="award">Turing Award</note>'
        '<url>https://mila.quebec/en/yoshua-bengio/</url>'
        '<url>https://orcid.org/0000-0002-9322-3515</url>'
        '</person>'
        '<r><article key="x"><url>https://example.com/paper.pdf</url></article></r>'
        '</dblpperson>'
    )
    info = extract(xml)
    assert info.get('_extractor') == 'DBLP person record'
    assert info.get('fullname') == 'Yoshua Bengio'
    assert info.get('dblp_pid') == '56/953'
    assert info.get('posts_count') == '1236'
    assert 'University of Montréal' in info.get('company', '')
    assert info.get('awards') == "['2018: Turing Award']"
    # Per-publication URL must NOT leak into `links`.
    assert info.get('links') == "['https://mila.quebec/en/yoshua-bengio/', 'https://orcid.org/0000-0002-9322-3515']"


def test_scholia_canonical_link_yields_wikidata_qid():
    """Scholia author page: canonical link exposes Wikidata QID; the rest of
    the page is JS-rendered, so QID is the only durable signal.
    """
    html = (
        '<!DOCTYPE html><html><head>'
        '<title>Scholia</title>'
        '<link rel="canonical" href="https://scholia.toolforge.org/author/Q3572699">'
        '</head><body><h1 id="h1">Author</h1></body></html>'
    )
    info = extract(html)
    assert info.get('_extractor') == 'Scholia author profile'
    assert info.get('wikidata_qid') == 'Q3572699'


def test_orcid_url_mutations_target_five_platforms():
    """A bare orcid.org/{id} URL fans out into the 5 ORCID-keyed endpoints."""
    from socid_extractor.main import mutate_url
    results = mutate_url('https://orcid.org/0000-0002-9322-3515')
    urls = {u for u, _hdrs in results}
    assert 'https://pub.orcid.org/v3.0/0000-0002-9322-3515/record' in urls
    assert 'https://api.openalex.org/authors/orcid:0000-0002-9322-3515' in urls
    assert 'https://arxiv.org/a/0000-0002-9322-3515' in urls
    assert 'https://dblp.org/orcid/0000-0002-9322-3515.xml' in urls
    assert 'https://scholia.toolforge.org/orcid/0000-0002-9322-3515' in urls
    # ORCID API mutation must carry the Accept: application/json header
    # (default content-negotiation returns XML).
    orcid_api = next((h for u, h in results if u.endswith('/v3.0/0000-0002-9322-3515/record')), None)
    assert orcid_api == {'Accept': 'application/json'}


# ---------------------------------------------------------------------------
# Structural / meta tests
# ---------------------------------------------------------------------------

def test_discourse_mutation_covers_the_shapes_maigret_stores():
    """maigret keeps Discourse accounts as {urlMain}/u/{username}/summary."""
    from socid_extractor.main import mutate_url

    def mutated(url):
        return [u for u, _ in mutate_url(url) if u.endswith('.json')]

    # the plain profile link, and the /summary one that goes into the database
    assert mutated('https://forum.ansible.com/u/sivel') == ['https://forum.ansible.com/u/sivel.json']
    assert mutated('https://forum.ansible.com/u/sivel/summary') == ['https://forum.ansible.com/u/sivel.json']
    # a forum living under a path, with the doubled slash the database renders
    assert mutated('https://www.freecodecamp.org/forum//u/JeremyLT/summary') == [
        'https://www.freecodecamp.org/forum/u/JeremyLT.json']
    # dots belong in Discourse usernames
    assert mutated('https://forum.cs-cart.ru/u/a.shishkin/summary') == [
        'https://forum.cs-cart.ru/u/a.shishkin.json']
    # but an already mutated URL must not collect a second .json
    assert mutated('https://forum.ansible.com/u/sivel.json') == []
    # and a thread is not a profile
    assert mutated('https://discuss.python.org/t/some-thread/1234') == []


def test_discourse_html_only_fires_on_a_profile():
    """Every page of a forum has the generator tag and other people's avatars."""
    shell = (
        '<meta name="generator" content="Discourse 2026.9.0-latest - https://github.com/discourse/discourse">'
        '<meta id="data-discourse-setup" data-discourse_theme_id="2">'
        '<meta property="og:image" content="https://cdn/user_avatar/forum.example/someone/45/1_2.png">'
    )
    profile = shell + '<link rel="canonical" href="https://forum.example/u/sivel">'
    topic = shell + '<link rel="canonical" href="https://forum.example/t/some-thread/1234">'

    assert extract(profile).get('username') == 'sivel'
    # a thread names whoever posted in it first — that is not the page's subject
    assert extract(topic) == {}
    # instances that refuse anonymous profiles still serve the canonical link, so a
    # username with nothing of the account's own attached is the request echoed back
    deny = ('<meta name="generator" content="Discourse 2026.9.0-latest">'
            '<meta id="data-discourse-setup" data-discourse_theme_id="2">'
            '<link rel="canonical" href="https://forum.example/u/sivel">')
    assert extract(deny) == {}

    
def test_a_broken_transform_skips_only_its_own_scheme():
    """A transform that gives up must not take the rest of the page with it."""
    from socid_extractor.schemes import schemes

    marker = '"pipeline-guard-fixture"'
    # transform() turns a PROCESS_ERRORS failure into {} — a dict, not the '{}'
    # string json.loads expects. Chains ending in json.dumps paper over it; this
    # one ends on the failure, like Reddit, DeviantArt and SlideShare do.
    broken = {
        'flags': [marker],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [lambda x: json.loads(x)['missing']],
    }
    working = {
        'flags': [marker],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [json.loads, lambda x: {'username': x['user']}, json.dumps],
        'fields': {'username': lambda x: x.get('username')},
    }

    original = dict(schemes)
    schemes.clear()
    schemes.update({'Broken fixture': broken, 'Working fixture': working, **original})
    try:
        info = extract('{"pipeline-guard-fixture": 1, "user": "bob"}')
    finally:
        schemes.clear()
        schemes.update(original)

    assert info.get('username') == 'bob'
    
    
def test_a_scheme_that_matches_non_json_skips_only_itself():
    """json.loads on a capture that is not JSON must not abandon the page."""
    from socid_extractor.schemes import schemes

    # the shape maigret's bot hit ~50 times a day: a scheme matched a page,
    # its first transform was json.loads, and the capture was not JSON
    marker = '"valueerror-guard-fixture"'
    broken = {
        'flags': [marker],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [json.loads, lambda x: {'username': x['user']}, json.dumps],
    }
    working = {
        'flags': [marker],
        'regex': r'"user": "(?P<username>[^"]+)"',
    }

    original = dict(schemes)
    schemes.clear()
    schemes.update({'Broken fixture': broken, 'Working fixture': working, **original})
    try:
        # trailing comma makes it invalid JSON, so json.loads raises
        info = extract('{"valueerror-guard-fixture": 1, "user": "bob",}')
    finally:
        schemes.clear()
        schemes.update(original)

    assert info.get('username') == 'bob'


def test_a_field_that_raises_valueerror_drops_only_that_field():
    """One unparseable value must not cost the rest of the record."""
    from socid_extractor.main import map_fields
    from socid_extractor.utils import parse_datetime

    # parse_datetime reads a 10-character value with no dash as a unix
    # timestamp, so a site that starts sending something else of that length
    # makes it raise — which used to abandon the whole page, username included
    scheme = {'fields': {
        'created_at': lambda x: parse_datetime(x['date']),
        'username': lambda x: x['user'],
    }}
    values = map_fields(scheme, {'date': 'not a date', 'user': 'bob'})

    assert values.get('username') == 'bob'
    assert not values.get('created_at')


def test_patreon_rsc_deref_reads_hex_row_ids():
    """Patreon's RSC row ids are hex — a decimal pattern quietly loses row 10 and up."""
    from socid_extractor.schemes import _patreon_rsc_deref

    rsc = '2:{"a":1}\n5f:Tb,hello there\n60:T5,short\n'

    assert _patreon_rsc_deref(rsc, '{"bio":"$5f"}') == '{"bio":"hello there"}'
    assert _patreon_rsc_deref(rsc, '{"bio":"$60"}') == '{"bio":"short"}'
    # a reference to a row that isn't there stays as it is, rather than blowing up
    assert _patreon_rsc_deref(rsc, '{"bio":"$ff"}') == '{"bio":"$ff"}'
    # and "$undefined" and friends are not row references at all
    assert _patreon_rsc_deref(rsc, '{"bio":"$undefined"}') == '{"bio":"$undefined"}'

    
def test_xenforo_ignores_the_member_listing():
    """A failed member search falls back to a listing full of other people's ids."""
    header = ('<meta property="og:url" content="https://forum.example/members/manumuskin.35/" />'
              '<span class="username" data-user-id="35">manumuskin</span>'
              '<div class="memberHeader-blurb"><time datetime="2003-07-20T18:23:00-0400"></time>'
              '<time datetime="2026-09-07T16:59:37-0400"></time></div>'
              '<a href="/search/member?user_id=35">9,193</a>')
    profile = extract(header)

    assert profile.get('uid') == '35'
    assert profile.get('username') == 'manumuskin'
    assert profile.get('posts_count') == '9193'
    assert profile.get('created_at') == '2003-07-20T18:23:00-0400'
    assert profile.get('latest_activity_at') == '2026-09-07T16:59:37-0400'

    # the listing carries member cards, so data-user-id is there — but it belongs
    # to whoever the forum felt like showing, and og:url points at the listing
    listing = ('<meta property="og:url" content="https://forum.example/members/" />'
               '<a href="/members/someone-else.4242/" data-user-id="4242">Someone Else</a>')
    assert extract(listing) == {}


def test_mediawiki_mutation_offers_both_api_paths():
    """api.php sits at the root on some wikis and under /w/ on others."""
    from socid_extractor.main import mutate_url

    def paths(url):
        return [u.split('?')[0] for u, _ in mutate_url(url)]

    # the shape maigret stores, with and without the /wiki/ subpath
    assert paths('https://wiki.openstreetmap.org/User:Leijurv') == [
        'https://wiki.openstreetmap.org/api.php', 'https://wiki.openstreetmap.org/w/api.php',
        'https://wiki.openstreetmap.org/mediawiki/api.php', 'https://wiki.openstreetmap.org/wiki/api.php']
    assert paths('https://imslp.org/wiki/User:Hfredrich416hk')[:2] == [
        'https://imslp.org/api.php', 'https://imslp.org/w/api.php']
    # the page's own path says nothing about the API's: wiki.dolibarr.org serves
    # the page under /index.php and the API at the root, and it is far from alone
    assert paths('https://wiki.dolibarr.org/index.php/User:Eldy')[0] == 'https://wiki.dolibarr.org/api.php'
    # a subpage of a user page is not the user
    assert 'ususers=Jimbo_Wales&' in mutate_url('https://en.wikipedia.org/wiki/User:Jimbo_Wales/sandbox')[0][0]


def test_mediawiki_user_page_needs_the_account_to_exist():
    """wgRelevantUserName is missing on a user page nobody registered."""
    page = ('<div class="mw-body-content">'
            'RLCONF={"wgCanonicalNamespace":"User","wgRelevantUserName":"Leijurv"}</div>')
    assert extract(page).get('username') == 'Leijurv'

    # the page still renders for an unregistered name, just without the variable
    missing = ('<div class="mw-body-content">'
               'RLCONF={"wgCanonicalNamespace":"User","mw-userpage-userdoesnotexist":1}</div>')
    assert extract(missing) == {}


def test_no_flag_subset_shadows():
    """Detect scheme pairs where one's flags are a subset of another's.

    If scheme A's flags ⊂ scheme B's flags and A appears *before* B in the
    dict, then B can never match because A always wins.  This test ensures
    every pair where one is a strict subset is ordered correctly (more specific
    first).
    """
    names = list(schemes.keys())
    for i, name_a in enumerate(names):
        flags_a = set(schemes[name_a]['flags'])
        for j, name_b in enumerate(names):
            if i == j:
                continue
            flags_b = set(schemes[name_b]['flags'])
            if flags_a < flags_b and i > j:
                # A has strictly fewer flags than B but comes AFTER B
                # This means the more specific B can never be reached
                # because less specific A matches first — that's fine.
                # The problem is the REVERSE: less specific before more specific.
                pass
            if flags_b < flags_a and i < j:
                # A (earlier) has MORE flags (more specific) than B (later) — correct order
                pass
            if flags_a < flags_b and i < j:
                # A (earlier) is LESS specific than B (later) — B is shadowed!
                raise AssertionError(
                    f'Scheme "{name_a}" (pos {i}, flags={flags_a}) shadows '
                    f'"{name_b}" (pos {j}, flags={flags_b}) because its flags '
                    f'are a strict subset and it appears earlier. '
                    f'Move "{name_b}" before "{name_a}".'
                )


def test_safe_deep_get():
    """Verify safe_deep_get traverses nested structures without raising."""
    data = {'a': {'b': [{'c': 42}]}}
    assert safe_deep_get(data, 'a', 'b', 0, 'c') == 42
    assert safe_deep_get(data, 'a', 'x') is None
    assert safe_deep_get(data, 'a', 'b', 99) is None
    assert safe_deep_get(None, 'a') is None
    assert safe_deep_get(data, 'a', 'b', 0, 'c', default='fallback') == 42
    assert safe_deep_get(data, 'z', default='fallback') == 'fallback'


def test_extract_next_data_helper():
    """Verify extract_next_data parses __NEXT_DATA__ from HTML."""
    html = '<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"x":1}}}</script>'
    result = extract_next_data(html)
    assert result == {"props": {"pageProps": {"x": 1}}}
    assert extract_next_data('no script here') == {}
    assert extract_next_data('') == {}


def test_next_data_page_props_helper():
    """Verify next_data_page_props extracts nested pageProps subkeys."""
    data = {"props": {"pageProps": {"user": {"name": "Alice"}}}}
    html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + '</script>'
    result = json.loads(next_data_page_props(html, 'user'))
    assert result == {"name": "Alice"}
    # Missing key returns empty dict serialized
    result2 = json.loads(next_data_page_props(html, 'nonexistent'))
    assert result2 == {}


def test_youtube_ytinitialdata():
    """YouTube ytInitialData: extract channel metadata from embedded JSON."""
    yt_data = {
        "metadata": {
            "channelMetadataRenderer": {
                "title": "Google",
                "externalId": "UCK8sQmJBp8GCxrOtXWBpyEA",
                "description": "Official Google channel",
                "vanityChannelUrl": "http://www.youtube.com/@Google",
                "avatar": {"thumbnails": [{"url": "https://yt3.googleusercontent.com/avatar.jpg"}]},
                "keywords": "Google Technology",
                "isFamilySafe": True,
                "facebookProfileId": "Google",
            }
        }
    }
    html = (
        '<!DOCTYPE html><html><head></head><body>'
        '<script>var ytInitialData = '
        + json.dumps(yt_data)
        + ';</script><script>var ytInitialPlayerResponse = {};</script>'
        '<div>channelMetadataRenderer present</div>'
        '</body></html>'
    )
    info = extract(html)
    assert info.get('youtube_channel_id') == 'UCK8sQmJBp8GCxrOtXWBpyEA'
    assert info.get('fullname') == 'Google'
    assert info.get('bio') == 'Official Google channel'
    assert 'yt3.googleusercontent.com' in info.get('image', '')
    assert info.get('channel_url') == 'http://www.youtube.com/@Google'
    assert info.get('keywords') == 'Google Technology'
    assert info.get('is_family_safe') == 'True'
    # 'Google' is a username, not a numeric ID
    assert info.get('facebook_username') == 'Google'
    assert 'facebook_id' not in info


def test_lesswrong_graphql_api():
    """Lesswrong GraphQL API: extract user profile from GQL response."""
    body = json.dumps({
        "data": {
            "user": {
                "result": {
                    "displayName": "Eliezer Yudkowsky",
                    "slug": "eliezer_yudkowsky",
                    "karma": 159624,
                    "createdAt": "2009-02-23T21:58:56.739Z",
                    "bio": "",
                }
            }
        }
    })
    info = extract(body)
    assert info.get('fullname') == 'Eliezer Yudkowsky'
    assert info.get('username') == 'eliezer_yudkowsky'
    assert info.get('karma') == '159624'
    assert info.get('created_at') == '2009-02-23T21:58:56.739Z'


def test_lesswrong_graphql_null_user():
    """Lesswrong GraphQL API: null user returns empty."""
    body = json.dumps({
        "data": {"user": None}
    })
    # Should not match — no "slug" or "karma" flags
    info = extract(body)
    assert not info.get('fullname')


def test_weibo_api_extracts_profile_fields():
    """Verifies the Weibo API scheme extracts user profile fields from JSON response."""
    body = json.dumps({
        "ok": 1,
        "data": {
            "user": {
                "id": 1733299783,
                "idstr": "1733299783",
                "screen_name": "郭靜Claire",
                "profile_image_url": "https://tvax2.sinaimg.cn/crop.0.0.1080.1080.50/67500e47ly8hape352btfj20u00u0mz1.jpg",
                "profile_url": "/u/1733299783",
                "verified": True,
                "verified_type": 0,
                "domain": "clairekuo",
                "avatar_large": "https://tvax2.sinaimg.cn/crop.0.0.1080.1080.180/67500e47ly8hape352btfj20u00u0mz1.jpg",
                "avatar_hd": "https://tvax2.sinaimg.cn/crop.0.0.1080.1080.1024/67500e47ly8hape352btfj20u00u0mz1.jpg",
                "verified_reason": "台湾女歌手",
                "description": "歌手郭静",
                "location": "台湾 台北市",
                "gender": "f",
                "followers_count": 3126727,
                "friends_count": 217,
                "statuses_count": 2248,
            }
        }
    }, separators=(',', ':'))
    info = extract(body)
    assert info.get('weibo_id') == '1733299783'
    assert info.get('username') == 'clairekuo'
    assert info.get('fullname') == '郭靜Claire'
    assert info.get('bio') == '歌手郭静'
    assert info.get('image') == 'https://tvax2.sinaimg.cn/crop.0.0.1080.1080.1024/67500e47ly8hape352btfj20u00u0mz1.jpg'
    assert info.get('gender') == 'f'
    assert info.get('location') == '台湾 台北市'
    assert info.get('verified') == 'True'
    assert info.get('verified_reason') == '台湾女歌手'
    assert info.get('follower_count') == '3126727'
    assert info.get('following_count') == '217'
    assert info.get('statuses_count') == '2248'


def test_weibo_api_url_mutations():
    """Verifies Weibo API url_mutations convert profile URLs to API endpoints."""
    from socid_extractor.main import mutate_url

    # Username URL pattern
    results = mutate_url('https://weibo.com/clairekuo')
    urls = [r[0] for r in results]
    assert 'https://weibo.com/ajax/profile/info?custom=clairekuo' in urls

    # User ID URL pattern
    results = mutate_url('https://weibo.com/u/6215884155')
    urls = [r[0] for r in results]
    assert 'https://weibo.com/ajax/profile/info?uid=6215884155' in urls


def test_picsart_facebook_uid_from_image():
    """Picsart: extract facebook_uid from graph.facebook.com avatar URL."""
    body = json.dumps({
        "id": 12345,
        "username": "testuser",
        "name": "Test User",
        "photo": "https://graph.facebook.com/231008367325211/picture?type=normal",
        "status_message": "Hello",
        "followers_count": 10,
        "following_count": 5,
        "likes_count": 100,
        "photos_count": 50,
        "is_verified": False,
        "remix_score": 0,
        "dashboard_visibility": True,
    })
    info = extract(body)
    assert info.get('facebook_uid') == '231008367325211'
    assert info.get('picsart_id') == '12345'


def test_picsart_no_facebook_uid_for_regular_avatar():
    """Picsart: no facebook_uid when avatar is not from graph.facebook.com."""
    body = json.dumps({
        "id": 99,
        "username": "other",
        "name": "Other",
        "photo": "https://cdn.picsart.com/avatars/photo.jpg",
        "remix_score": 0,
        "dashboard_visibility": True,
    })
    info = extract(body)
    assert not info.get('facebook_uid')
    assert info.get('picsart_id') == '99'


def test_product_hunt_og_profile():
    """Product Hunt: extract twitter_username and username from meta tags."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:site_name" content="Product Hunt">'
        '<meta property="og:type" content="profile">'
        '<meta name="twitter:creator" content="@rrhoover">'
        '<meta property="og:url" content="https://www.producthunt.com/@rrhoover">'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('twitter_username') == 'rrhoover'
    assert info.get('username') == 'rrhoover'


def test_taplink_og_profile():
    """Taplink: extract username, fullname and avatar from og:meta tags."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:image" content="https://taplink.st/a/0/5/e/e/c325e9.jpg?1">'
        '<meta property="og:type" content=website />'
        '<meta property="og:title" content="Selenagomez at Taplink"/>'
        '<meta property="og:url" content="https://taplink.cc/selenagomez"/>'
        '<meta property="og:site_name" content="Taplink"/>'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('fullname') == 'Selenagomez'
    assert info.get('username') == 'selenagomez'
    assert 'taplink.st' in info.get('image', '')


def test_taplink_nonexistent_user_not_matched():
    """Taplink: homepage (redirect for non-existent user) should NOT match."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:title" content="Taplink - landing page that drives your sales on Instagram">'
        '<meta property="og:url" content="https://taplink.at/en/">'
        '<meta property="og:site_name" content="Taplink">'
        '</head><body></body></html>'
    )
    info = extract(html)
    # Should not match Taplink scheme — no "at Taplink" in og:title
    assert not info.get('username')


def test_chess_com_html_profile():
    """Chess.com HTML: extract fullname, username and image from og:meta."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:title" content="John (John) - Chess Profile">'
        '<meta property="og:url" content="https://www.chess.com/member/john">'
        '<meta property="og:site_name" content="Chess.com">'
        '<meta property="og:image" content="https://www.chess.com/share/user/john">'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('fullname') == 'John'
    assert info.get('username') == 'John'
    assert info.get('image') == 'https://www.chess.com/share/user/john'


def test_roblox_html_profile():
    """Roblox HTML: extract username, uid and avatar from og:meta after redirect."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:site_name" content="Roblox">'
        '<meta property="og:title" content="john&#x27;s Profile">'
        '<meta property="og:type" content="profile">'
        '<meta property="og:url" content="https://www.roblox.com/users/2191/profile">'
        '<meta property="og:image" content="https://tr.rbxcdn.com/30DAY-Avatar-A852E46C43BF1A5E01BD1FDA883FD398-Png/352/352/Avatar/Png/noFilter">'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('username') == 'john'
    assert info.get('uid') == '2191'
    assert 'rbxcdn.com' in info.get('image', '')


def test_stack_exchange_api_json():
    """Stack Exchange API: extract user profile from /users?inname= JSON response."""
    body = json.dumps({
        "items": [{
            "account_id": 21543594,
            "reputation": 1,
            "user_id": 15880884,
            "user_type": "registered",
            "link": "https://stackoverflow.com/users/15880884/soxoj1",
            "profile_image": "https://www.gravatar.com/avatar/86d899547a5fce05b6a63e540878c69f",
            "display_name": "Soxoj1",
            "creation_date": 1620592473,
        }],
        "has_more": False,
    })
    info = extract(body)
    assert info.get('uid') == '15880884'
    assert info.get('account_id') == '21543594'
    assert info.get('username') == 'Soxoj1'
    assert 'gravatar.com' in info.get('image', '')
    assert info.get('reputation') == '1'
    assert info.get('link') == 'https://stackoverflow.com/users/15880884/soxoj1'
    assert info.get('created_at') == '1620592473'


def test_stack_exchange_api_empty_items():
    """Stack Exchange API: empty items array should not match."""
    body = json.dumps({"items": [], "has_more": False})
    info = extract(body)
    assert not info.get('uid')


def test_leetcode_graphql_api_json():
    """LeetCode GraphQL: extract user profile from matchedUser response."""
    body = json.dumps({
        "data": {
            "matchedUser": {
                "username": "soxoj",
                "profile": {
                    "realName": "Soxoj",
                    "aboutMe": "OSINT researcher",
                    "userAvatar": "https://assets.leetcode.com/users/soxoj/avatar_1561894548.png",
                    "countryName": "Russia",
                    "company": "Anthropic",
                    "school": "MIT",
                    "ranking": 5000001,
                },
            }
        }
    })
    info = extract(body)
    assert info.get('username') == 'soxoj'
    assert info.get('fullname') == 'Soxoj'
    assert info.get('bio') == 'OSINT researcher'
    assert 'leetcode.com' in info.get('image', '')
    assert info.get('country') == 'Russia'
    assert info.get('company') == 'Anthropic'
    assert info.get('school') == 'MIT'
    assert info.get('ranking') == '5000001'


def test_leetcode_graphql_empty_profile():
    """LeetCode GraphQL: empty realName/aboutMe should return None, not empty string."""
    body = json.dumps({
        "data": {
            "matchedUser": {
                "username": "emptyuser",
                "profile": {
                    "realName": "",
                    "aboutMe": "",
                    "userAvatar": "https://assets.leetcode.com/users/default.png",
                    "countryName": None,
                    "company": None,
                    "school": None,
                    "ranking": 999999,
                },
            }
        }
    })
    info = extract(body)
    assert info.get('username') == 'emptyuser'
    assert not info.get('fullname')
    assert not info.get('bio')
    assert not info.get('country')
    assert not info.get('company')


def test_boosty_api_json():
    """Boosty API: extract blog owner profile with telegram crosslink."""
    body = json.dumps({
        "id": 123,
        "title": "Организуем митапы",
        "description": [
            {"type": "text", "content": '["Канал про митапы","unstyled",[]]', "modificator": ""},
            {"type": "text", "content": "", "modificator": "BLOCK_END"},
        ],
        "owner": {
            "name": "OSINT mindset",
            "id": 10276482,
            "avatarUrl": "https://images.boosty.to/user/10276482/avatar",
            "externalApps": {
                "telegram": {"username": "soxoj", "hasAccount": True},
            },
        },
        "signedQuery": "abc123",
    })
    info = extract(body)
    assert info.get('uid') == '10276482'
    assert info.get('fullname') == 'OSINT mindset'
    assert 'boosty.to' in info.get('image', '')
    assert info.get('blog_title') == 'Организуем митапы'
    assert info.get('blog_description') == 'Канал про митапы'
    assert info.get('telegram_username') == 'soxoj'


def test_boosty_api_no_telegram():
    """Boosty API: missing telegram should return None, not crash."""
    body = json.dumps({
        "id": 456,
        "title": "Some Blog",
        "description": "",
        "owner": {
            "name": "Author",
            "id": 999,
            "avatarUrl": "https://images.boosty.to/user/999/avatar",
            "externalApps": {},
        },
        "signedQuery": "xyz",
    })
    info = extract(body)
    assert info.get('uid') == '999'
    assert info.get('fullname') == 'Author'
    assert not info.get('telegram_username')


def test_facebook_user_profile_meta_tags():
    """
    Verifies the **Facebook user profile** scheme extracts data from OG and app-link
    meta tags (the format served to crawlers by Facebook).

    **Check:** `uid`, `username`, `fullname`, `description`, and `image` are extracted
    from the meta tags in the HTML fixture.
    """
    html = (
        '<!DOCTYPE html>'
        '<html id="facebook" class="_9dls" lang="en" dir="ltr"><head>'
        '<title>Mark Zuckerberg</title>'
        '<meta property="al:android:app_name" content="Facebook" />'
        '<meta property="al:android:url" content="fb://profile/4" />'
        '<meta property="og:title" content="Mark Zuckerberg" />'
        '<meta property="og:description" content="Mark Zuckerberg. 121,000,000 likes" />'
        '<meta property="og:url" content="https://www.facebook.com/zuck/" />'
        '<meta property="og:image" content="https://lookaside.fbsbx.com/lookaside/crawler/media/?media_id=4" />'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('uid') == '4'
    assert info.get('username') == 'zuck'
    assert info.get('fullname') == 'Mark Zuckerberg'
    assert 'likes' in info.get('description', '')
    assert 'lookaside' in info.get('image', '')


def test_facebook_user_profile_no_match_without_og_title():
    """
    Verifies the **Facebook user profile** scheme does NOT match pages that lack
    ``og:title`` meta tag (e.g. login/error pages).
    """
    html = (
        '<!DOCTYPE html>'
        '<html id="facebook" lang="en"><head>'
        '<title>Error</title>'
        '</head><body><h1>Sorry, something went wrong.</h1></body></html>'
    )
    info = extract(html)
    assert not info.get('uid')
    assert not info.get('fullname')


def test_smule_profile_extraction():
    """
    Verifies the **Smule** scheme extracts user data from the inline
    ``Profile: {"user": ...}`` JSON block found in Smule profile pages.
    """
    user_data = {
        "user": {
            "account_id": 173,
            "handle": "Blue",
            "pic_url": "https://c-sf.smule.com/rs-z0/account/icon/v4_defpic.png",
            "url": "/Blue",
            "followers": "155",
            "followees": "0",
            "num_performances": "0",
            "is_following": False,
        }
    }
    html = (
        '<!DOCTYPE html><html><head>'
        '<title>Blue on Smule</title>'
        '</head><body>'
        '<script>smule.com Profile: ' + json.dumps(user_data) + '\n</script>'
        '</body></html>'
    )
    info = extract(html)
    assert info.get('uid') == '173'
    assert info.get('username') == 'Blue'
    assert info.get('image') == 'https://c-sf.smule.com/rs-z0/account/icon/v4_defpic.png'
    assert info.get('follower_count') == '155'
    assert info.get('following_count') == '0'


def test_warpcast_api_json():
    """Warpcast API: extract Farcaster profile with connected accounts."""
    body = json.dumps({
        "result": {
            "user": {
                "fid": 3,
                "displayName": "Dan Romero",
                "profile": {
                    "bio": {"text": "Building Farcaster", "mentions": []},
                    "url": "https://danromero.org",
                },
                "followerCount": 345000,
                "followingCount": 77,
                "username": "dwr",
                "pfp": {"url": "https://imagedelivery.net/abc/original", "verified": False},
                "connectedAccounts": [
                    {"connectedAccountId": "123", "platform": "x", "username": "dwr", "expired": False}
                ],
            },
            "collectionsOwned": [],
            "extras": {
                "fid": 3,
                "custodyAddress": "0x6b0bda3f2ffed5efc83fa8c024acff1dd45793f1",
            },
        }
    })
    info = extract(body)
    assert info.get('uid') == '3'
    assert info.get('username') == 'dwr'
    assert info.get('fullname') == 'Dan Romero'
    assert info.get('bio') == 'Building Farcaster'
    assert info.get('url') == 'https://danromero.org'
    assert 'imagedelivery.net' in info.get('image', '')
    assert info.get('follower_count') == '345000'
    assert info.get('following_count') == '77'
    assert info.get('twitter_username') == 'dwr'


def test_warpcast_api_no_connected_accounts():
    """Warpcast API: user with no connected accounts."""
    body = json.dumps({
        "result": {
            "user": {
                "fid": 999,
                "displayName": "Anon",
                "profile": {"bio": {"text": "", "mentions": []}, "url": ""},
                "followerCount": 0,
                "followingCount": 0,
                "username": "anon",
                "pfp": {"url": "https://example.com/avatar.png", "verified": False},
                "connectedAccounts": [],
            },
            "collectionsOwned": [],
            "extras": {"fid": 999},
        }
    })
    info = extract(body)
    assert info.get('uid') == '999'
    assert info.get('username') == 'anon'
    assert info.get('bio') is None
    assert info.get('twitter_username') is None


def test_paragraph_api_json():
    """Paragraph API: extract blog profile with wallet, bio, socials."""
    body = json.dumps({
        "id": "abc123",
        "userId": "user456",
        "name": "ZachXBT",
        "reputation": "MEDIUM_LOW",
        "needToSetup": False,
        "lowercase_url": "@zachxbt",
        "url": "@zachXBT",
        "updatedAt": 1763923578663,
        "latestPostModifiedTs": 1763923734274,
        "social": {"twitter": "zachxbt"},
        "logo_url": None,
        "user": {
            "id": "user456",
            "displayName": {"name": "ZachXBT", "isTruncated": False, "fullName": "ZachXBT"},
            "authorName": "ZachXBT",
            "authorBio": "Scam survivor turned investigator",
            "avatar_url": "https://storage.googleapis.com/papyrus_images/avatar.jpg",
            "social": {"twitter": "zachxbt ", "github": "", "facebook": "", "instagram": ""},
            "wallet_address": "0x23dBf06665155FA55E7944803D43580a73ffa9b0",
        },
    })
    info = extract(body)
    assert info.get('uid') == 'abc123'
    assert info.get('paragraph_user_id') == 'user456'
    assert info.get('fullname') == 'ZachXBT'
    assert info.get('username') == 'zachxbt'
    assert info.get('bio') == 'Scam survivor turned investigator'
    assert 'papyrus_images' in info.get('image', '')
    assert '2025' in info.get('updated_at', '')  # 1763923578663 → datetime string
    assert '2025' in info.get('latest_activity_at', '')  # 1763923734274 → datetime string
    assert info.get('twitter_username') == 'zachxbt'  # trailing space stripped
    assert info.get('github_username') is None  # empty string → None
    assert info.get('facebook_username') is None  # empty string → None
    assert info.get('instagram_username') is None
    assert info.get('wallet_address') == '0x23dBf06665155FA55E7944803D43580a73ffa9b0'


def test_paragraph_api_json_without_reputation():
    """Since December 2026 the API sends neither "reputation" nor "needToSetup"."""
    info = extract(json.dumps({
        "id": "abc123", "userId": "user456", "name": "Jo", "url": "@Jo", "lowercase_url": "@jo",
        "user": {"id": "user456", "displayName": {"name": "Jo", "isTruncated": False, "fullName": "Jo"},
                 "social": {"twitter": "jo_example"}},
        "searchIndexing": {"indexable": False, "reason": "untrusted"},
    }))
    assert info.get('uid') == 'abc123'
    assert info.get('username') == 'jo'
    assert info.get('twitter_username') == 'jo_example'


def test_fragment_html():
    """Fragment: extract Telegram username, TON wallet, sale price, and purchase date."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<title>durov – Fragment</title>'
        '<meta property="og:site_name" content="Fragment Auctions">'
        '</head><body>'
        '<div class="table-cell-value tm-value icon-before icon-ton">3</div>'
        '<a href="https://tonviewer.com/EQBsfrfaZbp2AZsMTXjrO5h7SxegzOkMfYkiHq8hEmspNtxl" '
        'class="tm-wallet" target="_blank">EQBs...Ntxl</a>'
        '<div class="tm-datetime"><time datetime="2024-03-17T19:36:21+00:00">17 Mar 2024</time></div>'
        '</body></html>'
    )
    info = extract(html)
    assert info.get('telegram_username') == 'durov'
    assert info.get('ton_wallet') == 'EQBsfrfaZbp2AZsMTXjrO5h7SxegzOkMfYkiHq8hEmspNtxl'
    assert info.get('sale_price') == '3'
    assert info.get('purchased_at') == '2024-03-17T19:36:21+00:00'


def test_tonometerbot_html():
    """Tonometerbot: extract username and stats from OG meta tags."""
    html = (
        '<!DOCTYPE html><html lang="en"><head>'
        '<meta property="og:title" content="@jaga1985"/>'
        '<meta property="og:site_name" content="TonometerBot"/>'
        '<meta property="og:description"\n'
        '      content="@jaga1985, Subscribers: 21, NFT\'s: 111 "/>'
        '</head><body></body></html>'
    )
    info = extract(html)
    assert info.get('username') == 'jaga1985'
    assert info.get('subscriber_count') == '21'
    assert info.get('nft_count') == '111'


def test_spatial_next_data():
    """Spatial: extract profile from __NEXT_DATA__ with socialLinks."""
    user_data = {
        "isPrivate": False,
        "userID": "5eceef2dfa7f113e938acf63",
        "username": "rammy",
        "displayName": "Rammy",
        "about": "VR world builder",
        "avatarImageURL": "https://api.avatarsdk.com/avatars/abc/preview/",
        "numFollowers": 51,
        "numFollowing": 64,
        "socialLinks": {
            "usernameDiscord": "rammy.b",
            "usernameTwitter": "rammyvr",
            "usernameInstagram": "",
            "usernameLinkedin": "",
            "usernameTiktok": "",
        },
        "totalSpacesCount": 8,
    }
    next_data = json.dumps({
        "props": {
            "pageProps": {
                "dehydratedState": {
                    "mutations": [],
                    "queries": [{"state": {"data": user_data}}],
                },
                "username": "rammy",
            }
        }
    })
    html = f'<script id="__NEXT_DATA__" type="application/json">{next_data}</script>'
    info = extract(html)
    assert info.get('uid') == '5eceef2dfa7f113e938acf63'
    assert info.get('username') == 'rammy'
    assert info.get('fullname') == 'Rammy'
    assert info.get('bio') == 'VR world builder'
    assert 'avatarsdk.com' in info.get('image', '')
    assert info.get('follower_count') == '51'
    assert info.get('following_count') == '64'
    assert info.get('discord_username') == 'rammy.b'
    assert info.get('twitter_username') == 'rammyvr'
    assert info.get('instagram_username') is None
    assert info.get('tiktok_username') is None


def test_opensea_full_profile():
    """OpenSea: extract profile from ld+json with bio, image, links."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:title" content="Zachxbt - Profile | OpenSea">'
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"ProfilePage","name":"Zachxbt",'
        '"image":"https://i2c.seadn.io/profiles/0x67d890/avatar.jpeg",'
        '"mainEntity":{"@type":"Person","name":"Zachxbt",'
        '"image":"https://i2c.seadn.io/profiles/0x67d890/avatar.jpeg",'
        '"description":"On-chain sleuth",'
        '"url":"https://opensea.io/Zachxbt",'
        '"sameAs":["https://investigations.notion.site/"]}}'
        '</script></head><body></body></html>'
    )
    info = extract(html)
    assert info.get('username') == 'Zachxbt'
    assert info.get('uid') == 'Zachxbt'
    assert info.get('bio') == 'On-chain sleuth'
    assert 'seadn.io' in info.get('image', '')
    assert 'notion.site' in info.get('links', '')


def test_opensea_minimal_profile():
    """OpenSea: profile without bio/image (wallet as uid)."""
    html = (
        '<!DOCTYPE html><html><head>'
        '<meta property="og:title" content="vitalik - Profile | OpenSea">'
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"ProfilePage","name":"vitalik",'
        '"image":"",'
        '"mainEntity":{"@type":"Person","name":"vitalik",'
        '"image":"","description":"",'
        '"url":"https://opensea.io/0xd0770174161c0de87242775e7ef32c733e144ac4"}}'
        '</script></head><body></body></html>'
    )
    info = extract(html)
    assert info.get('username') == 'vitalik'
    assert info.get('uid') == '0xd0770174161c0de87242775e7ef32c733e144ac4'
    assert info.get('bio') is None
    assert info.get('image') is None


def test_hive_blog_full_profile():
    """Hive Blog: extract profile from inline JSON with stats."""
    profile_data = {
        "community": {},
        "global": {},
        "offchain": {},
        "user": {},
        "transaction": {},
        "discussion": {},
        "routing": {},
        "app": {},
        "userProfiles": {
            "profiles": {
                "blocktrades": {
                    "active": "2026-04-03T15:42:30",
                    "created": "2016-03-30T00:04:33",
                    "name": "blocktrades",
                    "context": {"followed": False, "muted": False},
                    "metadata": {
                        "profile": {
                            "about": "Exchange cryptocurrency fast and easy",
                            "cover_image": "https://example.com/cover.jpg",
                            "location": "Worldwide",
                            "name": "BlockTrades",
                            "profile_image": "https://example.com/avatar.png",
                            "website": "https://blocktrades.us",
                        }
                    },
                    "post_count": 4904,
                    "reputation": 79.75,
                    "id": 441,
                    "stats": {"followers": 30932, "following": 47, "rank": 0},
                }
            }
        },
        "search": {},
    }
    html = f'<script type="application/json" data-iso-key="_0">{json.dumps(profile_data)}</script>'
    info = extract(html)
    assert info.get('uid') == '441'
    assert info.get('username') == 'blocktrades'
    assert info.get('fullname') == 'BlockTrades'
    assert info.get('bio') == 'Exchange cryptocurrency fast and easy'
    assert info.get('image') == 'https://example.com/avatar.png'
    assert info.get('image_bg') == 'https://example.com/cover.jpg'
    assert info.get('website') == 'https://blocktrades.us'
    assert info.get('location') == 'Worldwide'
    assert info.get('reputation') == '79.75'
    assert info.get('posts_count') == '4904'
    assert info.get('follower_count') == '30932'
    assert info.get('following_count') == '47'
    assert info.get('created_at') == '2016-03-30T00:04:33'
    assert info.get('latest_activity_at') == '2026-04-03T15:42:30'


def test_hive_blog_empty_profile():
    """Hive Blog: user with empty metadata fields returns None for optional fields."""
    profile_data = {
        "community": {},
        "global": {},
        "userProfiles": {
            "profiles": {
                "newuser": {
                    "active": "2025-01-01T00:00:00",
                    "created": "2025-01-01T00:00:00",
                    "name": "newuser",
                    "metadata": {
                        "profile": {
                            "about": "",
                            "cover_image": "",
                            "location": "",
                            "name": "",
                            "profile_image": "",
                            "website": "",
                        }
                    },
                    "post_count": 0,
                    "reputation": 25,
                    "id": 999999,
                    "stats": {"followers": 0, "following": 0},
                }
            }
        },
    }
    html = f'<script type="application/json" data-iso-key="_0">{json.dumps(profile_data)}</script>'
    info = extract(html)
    assert info.get('uid') == '999999'
    assert info.get('username') == 'newuser'
    assert info.get('fullname') is None
    assert info.get('bio') is None
    assert info.get('image') is None
    assert info.get('website') is None


def test_vimeo_html_ld_json():
    """Vimeo HTML: extract profile from ld+json ProfilePage with social crosslinks."""
    ld_json = json.dumps([{
        "dateCreated": "2006-12-11T19:57:24Z",
        "dateModified": "2022-08-01T02:48:55Z",
        "url": "https://vimeo.com/testuser",
        "mainEntity": {
            "@type": "Person",
            "name": "Test User",
            "identifier": 12345,
            "alternateName": "testuser",
            "interactionStatistic": {
                "@type": "InteractionCounter",
                "interactionType": "https://schema.org/FollowAction",
                "userInteractionCount": 1621,
            },
            "agentInteractionStatistic": {
                "@type": "InteractionCounter",
                "interactionType": "https://schema.org/WriteAction",
                "userInteractionCount": 519,
            },
            "description": "Bio with &#039;quotes&#039; and entities",
            "image": "https://i.vimeocdn.com/portrait/12345_640x640",
            "url": "/testuser",
            "sameAs": [
                "https://vimeo.com/testuser",
                "http://testuser.example.com",
                "http://twitter.com/testuser",
                "https://www.instagram.com/testuser/",
                "https://www.facebook.com/testuser/",
                "https://www.youtube.com/@testuser/",
                "https://www.tiktok.com/@testuser",
                "https://www.linkedin.com/in/testuser/",
            ],
        },
        "potentialAction": {
            "@type": "ViewAction",
            "target": "vimeo://app.vimeo.com/users/12345",
        },
        "@type": "ProfilePage",
        "@context": "http://schema.org",
    }])
    html_page = (
        '<!DOCTYPE html><html><head>'
        f'<script type="application/ld+json">{ld_json}</script>'
        '</head><body></body></html>'
    )
    info = extract(html_page)
    assert info.get('uid') == '12345'
    assert info.get('username') == 'testuser'
    assert info.get('fullname') == 'Test User'
    assert info.get('bio') == "Bio with 'quotes' and entities"
    assert 'vimeocdn.com' in info.get('image', '')
    assert info.get('created_at') == '2006-12-11T19:57:24Z'
    assert info.get('updated_at') == '2022-08-01T02:48:55Z'
    assert info.get('follower_count') == '1621'
    assert info.get('videos_count') == '519'
    assert info.get('twitter_url') == 'http://twitter.com/testuser'
    assert info.get('instagram_url') == 'https://www.instagram.com/testuser/'
    assert info.get('facebook_url') == 'https://www.facebook.com/testuser/'
    assert info.get('youtube_url') == 'https://www.youtube.com/@testuser/'
    assert info.get('tiktok_url') == 'https://www.tiktok.com/@testuser'
    assert info.get('linkedin_url') == 'https://www.linkedin.com/in/testuser/'
    # vimeo.com self-link should be excluded from `links`
    assert 'vimeo.com/testuser' not in info.get('links', '')
    assert 'testuser.example.com' in info.get('links', '')


def test_vimeo_html_minimal_profile():
    """Vimeo HTML: profile with no external links and no description."""
    ld_json = json.dumps([{
        "dateCreated": "2020-01-01T00:00:00Z",
        "dateModified": "2020-01-01T00:00:00Z",
        "url": "https://vimeo.com/minimal",
        "mainEntity": {
            "@type": "Person",
            "name": "Minimal",
            "identifier": 99999,
            "alternateName": "minimal",
            "image": "https://i.vimeocdn.com/portrait/default",
            "sameAs": ["https://vimeo.com/minimal"],
        },
        "potentialAction": {"target": "vimeo://app.vimeo.com/users/99999"},
        "@type": "ProfilePage",
    }])
    html_page = (
        '<!DOCTYPE html><html><head>'
        f'<script type="application/ld+json">{ld_json}</script>'
        '</head><body></body></html>'
    )
    info = extract(html_page)
    assert info.get('uid') == '99999'
    assert info.get('username') == 'minimal'
    assert info.get('fullname') == 'Minimal'
    assert info.get('bio') is None
    assert info.get('twitter_url') is None
    assert info.get('links') is None


def test_discourse_api_json():
    """Discourse API: extract user fields from JSON response."""
    body = json.dumps({
        "user": {
            "id": 42,
            "username": "jdoe",
            "name": "John Doe",
            "title": "Regular",
            "bio_raw": "Hello from Discourse.",
            "website": "https://example.com",
            "location": "New York",
            "avatar_template": "/user_avatar/meta.discourse.org/jdoe/{size}/1234.png",
            "trust_level": 2,
            "moderator": False,
            "admin": False,
            "badge_count": 5,
            "profile_view_count": 100,
            "created_at": "2020-01-15T10:00:00.000Z",
            "last_seen_at": "2024-03-01T08:30:00.000Z",
        },
        "trust_level": 2,
        "badge_count": 5,
        "profile_view_count": 100,
    })
    info = extract(body)
    assert info.get('uid') == '42'
    assert info.get('username') == 'jdoe'
    assert info.get('fullname') == 'John Doe'
    assert info.get('title') == 'Regular'
    assert info.get('bio') == 'Hello from Discourse.'
    assert info.get('website') == 'https://example.com'
    assert info.get('location') == 'New York'
    assert '240' in info.get('image', '')
    assert info.get('trust_level') == '2'
    assert info.get('badge_count') == '5'
    assert info.get('views_count') == '100'
    assert info.get('created_at') == '2020-01-15T10:00:00.000Z'
    assert info.get('latest_activity_at') == '2024-03-01T08:30:00.000Z'


def test_github_api_url_mutations():
    """GitHub API: profile URLs of shape `github.com/{username}` are
    rewritten to the REST endpoint `api.github.com/users/{username}`
    so the CLI can fetch the JSON user object automatically. The
    mutation must match the bare profile path only — repo paths
    (e.g. `github.com/torvalds/linux`) must not fire so we don't
    waste an API hit on `/users/torvalds/linux`."""
    from socid_extractor.main import mutate_url

    # Bare profile URL → API user endpoint
    for url in (
        'https://github.com/soxoj',
        'http://github.com/soxoj',
        'https://www.github.com/soxoj',
        'https://github.com/soxoj/',
    ):
        urls = [r[0] for r in mutate_url(url)]
        assert 'https://api.github.com/users/soxoj' in urls, url

    # Repo URL must NOT be rewritten to /users/torvalds/linux
    urls = [r[0] for r in mutate_url('https://github.com/torvalds/linux')]
    assert not any('api.github.com/users/' in u for u in urls)


def test_github_social_accounts_api():
    """GitHub /users/{u}/social_accounts: separate endpoint that lists
    accounts the main /users/{u} response doesn't expose. Schema must
    fire on this array shape, surface every URL in `links`, and parse
    handles for each known provider (twitter, bluesky, mastodon,
    linkedin, youtube, twitch, facebook, instagram, reddit)."""
    # Real GitHub API responses are compact (no whitespace) — flag
    # `'"provider":"'` won't match if json.dumps adds default spaces.
    page = json.dumps([
        {"provider": "twitter",   "url": "https://twitter.com/sox0j"},
        {"provider": "bluesky",   "url": "https://bsky.app/profile/soxoj.bsky.social"},
        {"provider": "mastodon",  "url": "https://infosec.exchange/@soxoj"},
        {"provider": "linkedin",  "url": "https://www.linkedin.com/in/soxoj/"},
        {"provider": "youtube",   "url": "https://www.youtube.com/@soxoj"},
        {"provider": "twitch",    "url": "https://www.twitch.tv/soxoj"},
        {"provider": "facebook",  "url": "https://www.facebook.com/soxoj"},
        {"provider": "instagram", "url": "https://www.instagram.com/soxoj"},
        {"provider": "reddit",    "url": "https://www.reddit.com/user/soxoj"},
    ], separators=(',', ':'))
    info = extract(page)
    assert info.get('_extractor') == 'GitHub Social Accounts API'
    assert info.get('twitter_username') == 'sox0j'
    assert info.get('bluesky_username') == 'soxoj'
    assert info.get('mastodon_username') == 'soxoj'
    assert info.get('linkedin_username') == 'soxoj'
    assert info.get('youtube_username') == 'soxoj'
    assert info.get('twitch_username') == 'soxoj'
    assert info.get('facebook_username') == 'soxoj'
    assert info.get('instagram_username') == 'soxoj'
    assert info.get('reddit_username') == 'soxoj'
    assert 'https://bsky.app/profile/soxoj.bsky.social' in info.get('links', '')
    assert 'https://infosec.exchange/@soxoj' in info.get('links', '')


def test_github_social_accounts_api_keeps_bluesky_custom_domain():
    """GitHub social accounts: custom Bluesky domains are preserved."""
    page = json.dumps([
        {"provider": "bluesky", "url": "https://bsky.app/profile/jay.bsky.team"},
    ], separators=(',', ':'))
    info = extract(page)
    assert info.get('bluesky_username') == 'jay.bsky.team'


def test_github_social_accounts_url_mutation():
    """GitHub Social Accounts API: bare profile URL `github.com/{u}`
    auto-mutates to the social_accounts endpoint so the CLI can fetch
    Bluesky/Mastodon/etc. without a second manual call."""
    from socid_extractor.main import mutate_url
    urls = [r[0] for r in mutate_url('https://github.com/soxoj')]
    assert 'https://api.github.com/users/soxoj/social_accounts' in urls


def test_gitlab_api_with_public_email():
    """Gitlab API: response from /api/v4/users?username=… exposes
    `public_email` and `web_url` in addition to the basic identity
    fields. The scheme requires `"public_email"` in flags so it only
    fires on the array-form user-search response, then surfaces the
    email as both `email` and `emails`, and the profile URL as
    `website`."""
    page = json.dumps([{
        "id": 1244269,
        "username": "ainslie",
        "public_email": "ainslie@example.com",
        "name": "ainslie cleverdon",
        "state": "active",
        "avatar_url": "https://secure.gravatar.com/avatar/eb7d.jpg",
        "web_url": "https://gitlab.com/ainslie",
    }])
    info = extract(page)
    assert info.get('_extractor') == 'Gitlab API'
    assert info.get('uid') == '1244269'
    assert info.get('username') == 'ainslie'
    assert info.get('fullname') == 'ainslie cleverdon'
    assert info.get('state') == 'active'
    assert info.get('email') == 'ainslie@example.com'
    assert 'ainslie@example.com' in info.get('emails', '')
    assert info.get('website') == 'https://gitlab.com/ainslie'


def _deviantart_fixture(extra_user_fields=''):
    """Build a minimal page that triggers the DeviantArt scheme.

    The embedded user object is in the same escaped-JSON shape DeviantArt
    uses (`\\"key\\":\\"val\\"`). `extra_user_fields` lets a test append
    fields *after* `legacyTextEditUrl` — the position where the old
    regex terminator would stop, leaving unbalanced braces.
    """
    user = (
        r'{\"username\":\"rootkea\",\"country\":\"Antarctica\",'
        r'\"gender\":\"\",\"tagline\":\"hi\",\"website\":\"x.com\",'
        r'\"socialLinks\":[],\"twitterUsername\":\"\",'
        r'\"textContent\":{\"excerpt\":\"bio\"},'
        r'\"devidDeviation\":{\"author\":{\"usericon\":\"u.jpg\"}},'
        r'\"deviantFor\":352125671,'
        r'\"legacyTextEditUrl\":\"\\\/users\\\/edit\"'
        + (',' + extra_user_fields if extra_user_fields else '')
        + r'}'
    )
    return '<script>window.deviantART = {};\n' + user + '\n</script>'


def test_deviantart_user_object_with_trailing_fields_does_not_crash():
    """Regression for soxoj/socid-extractor#255.

    Some DeviantArt profiles embed user fields *after* `legacyTextEditUrl`
    (e.g. `isNewDeviant`). The old regex terminator `legacyTextEditUrl.+?})`
    stopped at the first `})` inside `devidDeviation`, leaving the captured
    slice with unbalanced braces and crashing `json.loads` in `extract()`.
    The fix widens the regex and uses `raw_decode` to trim at the real
    matching brace.
    """
    page = _deviantart_fixture(
        extra_user_fields=r'\"isNewDeviant\":false,\"isWatching\":false'
    )
    info = extract(page)
    assert info.get('_extractor') == 'DeviantArt'
    assert info.get('username') == 'rootkea'
    assert info.get('country') == 'Antarctica'


def test_deviantart_user_object_without_trailing_fields_still_works():
    """The fix must not regress the simpler shape (no fields after
    `legacyTextEditUrl`) that the original regex was written for.
    """
    info = extract(_deviantart_fixture())
    assert info.get('_extractor') == 'DeviantArt'
    assert info.get('username') == 'rootkea'
    assert info.get('country') == 'Antarctica'


def test_bunq_me_fundraiser_profile_api_json():
    """bunq.me API: POST `api.bunq.me/v1/bunqme-fundraiser-profile` JSON (synthetic data).

    **Check:** `uid`, `username` (from the bunq.me URL), `fullname`, `image`,
    `country_code`, `iban`, `bunq_invite_username` (verbatim), `account_type`;
    a 404 error body does not match.
    """
    body = json.dumps({"Response": [{"BunqMeFundraiserProfile": {
        "uuid": "00000000-0000-4000-8000-000000000001",
        "color": None,
        "alias": {
            "iban": "NL00BUNQ0000000000",
            "display_name": "J. Doe",
            "avatar": {"image": [{"urls": [{"type": "ORIGINAL", "url": "https://example.com/a.jpg"}]}]},
            "label_user": {"display_name": "Jane", "public_nick_name": "Jane", "country": "000",
                           "type": "PERSON"},
            "country": "NL",
        },
        "currency": "EUR",
        "description": "",
        "pointer": {"type": "URL", "value": "https://bunq.me/janedoe", "name": "https://bunq.me/janedoe"},
        "status": "ACTIVE",
        "invite_profile_name": "JaneMagentaLemur123456",
    }}]})
    info = extract(body)
    assert info.get('uid') == '00000000-0000-4000-8000-000000000001'
    assert info.get('username') == 'janedoe'
    assert info.get('fullname') == 'J. Doe'
    assert info.get('image') == 'https://example.com/a.jpg'
    assert info.get('country_code') == 'NL'
    assert 'bio' not in info
    assert info.get('iban') == 'NL00BUNQ0000000000'
    assert info.get('bunq_invite_username') == 'JaneMagentaLemur123456'
    assert info.get('account_type') == 'PERSON'

    not_found = '{"Error":[{"error_description":"bunq.me fundraiser profile not found."}]}'
    assert extract(not_found) == {}


def _bunq_me_body(country, iban):
    """Minimal synthetic bunq.me fundraiser-profile response."""
    return json.dumps({"Response": [{"BunqMeFundraiserProfile": {
        "uuid": "00000000-0000-4000-8000-000000000002",
        "alias": {"iban": iban, "display_name": "J. Doe", "country": country,
                  "label_user": {"display_name": "Jane", "type": "PERSON"}},
        "pointer": {"type": "URL", "value": "https://bunq.me/janedoe"},
    }}]})


def test_bunq_me_api_all_supported_iban_countries():
    """bunq.me API: every country bunq currently issues IBANs in (DE, FR, IE, ES, IT, NL).

    **Check:** `country_code` and `iban` come through verbatim for each country's
    IBAN format (synthetic, all-zero account numbers of the correct length).
    """
    cases = {
        'DE': 'DE00000000000000000000',        # 22
        'FR': 'FR0000000000000000000000000',   # 27
        'IE': 'IE00BUNQ00000000000000',        # 22
        'ES': 'ES0000000000000000000000',      # 24
        'IT': 'IT00X0000000000000000000000',   # 27
        'NL': 'NL00BUNQ0000000000',            # 18
    }
    for country, iban in cases.items():
        info = extract(_bunq_me_body(country, iban))
        assert info.get('country_code') == country, country
        assert info.get('iban') == iban, country


def test_bunq_me_api_country_code_and_iban_country_can_differ():
    """bunq.me API: `country_code` (alias.country) and the IBAN country are independent.

    **Check:** a mismatched pair (NL account country, DE IBAN) is reported as-is;
    neither value is derived from or overridden by the other.
    """
    info = extract(_bunq_me_body('NL', 'DE00000000000000000000'))
    assert info.get('country_code') == 'NL'
    assert info.get('iban') == 'DE00000000000000000000'


def _github_user_body(extra=''):
    # shortened api.github.com/users/<login> response; the fields the scheme
    # reads, in GitHub's own order, with room for the authorized-only tail
    return (
        '{\n  "login": "octocat",\n  "id": 583231,\n'
        '  "avatar_url": "https://avatars.githubusercontent.com/u/583231?v=4",\n'
        '  "gravatar_id": "",\n  "name": "The Octocat",\n  "company": "@github",\n'
        '  "blog": "https://github.blog",\n  "location": "San Francisco",\n'
        '  "bio": "A cat",\n  "twitter_username": "github",\n'
        '  "public_repos": 8,\n  "public_gists": 8,\n  "followers": 9999,\n'
        '  "following": 9,\n  "hireable": null,\n'
        '  "created_at": "2011-01-25T18:44:36Z",\n'
        '  "gists_url": "https://api.github.com/users/octocat/gists{/gist_id}",\n'
        '  "received_events_url": "https://api.github.com/users/octocat/received_events"'
        + extra + '\n}'
    )


def test_github_api_authorized_own_account_response():
    """An api.github.com user response that carries the authorized-only tail.

    **Check:** asking about the account that owns the token adds seven private
    fields, the last of them a nested `plan` object. Its closing brace sits on
    a line of its own, so a non-greedy regex under re.MULTILINE used to cut the
    JSON short there and the whole page's extraction died on the truncation.
    """
    authorized_tail = (
        ',\n  "private_gists": 1,\n  "total_private_repos": 3,\n'
        '  "owned_private_repos": 3,\n  "disk_usage": 12345,\n'
        '  "collaborators": 0,\n  "two_factor_authentication": true,\n'
        '  "plan": {\n    "name": "free",\n    "space": 976562499,\n'
        '    "collaborators": 0,\n    "private_repos": 10000\n  }'
    )
    public = extract(_github_user_body())
    authorized = extract(_github_user_body(authorized_tail))

    assert public.get('uid') == '583231'
    # the private tail must not cost us a single public field
    assert authorized == public


def test_buymeacoffee_api_fixture():
    """The creator API: identity from data.profile, slug as username, empty strings dropped."""
    page = json.dumps({'data': {
        'fk_user_id': 15104, 'project_slug': 'johndoe', 'project_editor_name': 'John Doe',
        'profile': {'profile_full_name': 'John Doe', 'profile_country': 'GB', 'profile_is_verified': False,
                    'profile_picture_url': 'https://cdn.buymeacoffee.com/uploads/profile_pictures/a.png'},
        'attributes': {'created_at': '2023-09-13T10:06:12.000000Z'},
        'project_description_small': 'Designer', 'project_website': '', 'project_twitter_handle': None,
        'followers_count': '5', 'posts_count': 0,
    }})
    info = extract(page)
    assert info['_extractor'] == 'BuyMeACoffee API'
    assert info['uid'] == '15104'
    assert info['username'] == 'johndoe'
    assert info['fullname'] == 'John Doe'
    assert info['country_code'] == 'GB'
    assert info['follower_count'] == '5'
    assert info['created_at'] == '2023-09-13T10:06:12.000000Z'
    assert 'website' not in info and 'twitter_username' not in info


def test_buymeacoffee_and_medium_mutations():
    """Profile URLs are sent to the endpoints that are not behind a challenge."""
    assert mutate_url('https://buymeacoffee.com/johndoe')[0][0] == 'https://app.buymeacoffee.com/api/creators/slug/johndoe'
    assert mutate_url('https://medium.com/@lys1n')[0][0] == 'https://medium.com/feed/@lys1n'
    # the feed URL itself is not mutated again
    assert not [u for u, _ in mutate_url('https://medium.com/feed/@lys1n') if u.startswith('https://medium.com/feed/')]


def test_tweakers_profile_fixture():
    """Ranking prefixes and Dutch thousands separators are stripped; a profile
    that was never edited has no updated_at; empty personal fields are left out."""
    page = '''<title>Jan - Profiel - Tweakers</title>
    <div class="galleryHeading"><a href="https://tweakers.net/gallery/4242/" class="thumb community">
    <img src="https://tweakers.net/i/x/u/4242/a.png"></a>
    <div class="memberInfo"><h1>Jan </h1>
    <p class="registered">Geregistreerd op 3 maart 2010. </p></div></div>
    <table class="galleryInnerTable">
    <tr><td class="title">Woonplaats</td><td>Utrecht</td></tr>
    <tr><td class="title">Aantal reacties</td><td> <span class="ranking">#817</span>
      <a href="#">2.585</a> (0,32 per dag) </td></tr>
    <tr><td class="title">Laatste reactie</td><td>1 januari 2026 09:05</td></tr>
    </table>'''
    info = extract(page)
    assert info['_extractor'] == 'Tweakers profile'
    assert info['uid'] == '4242'
    assert info['username'] == 'Jan'
    assert info['created_at'] == '2010-03-03'
    assert 'updated_at' not in info
    assert 'fullname' not in info
    assert info['location'] == 'Utrecht'
    assert info['comments_count'] == '2585'
    assert info['latest_activity_at'] == '2026-01-01 09:05'


def test_phpbb_author_search_activity():
    """An author search adds the latest posts: an older theme keeps the date in a
    plain <dd>, the hit count may carry a thousands separator, and forum/topic
    names are unescaped and listed once, in order."""
    post = '''<dl class="postprofile"> <dt class="author"> <a href="./memberlist.php?mode=viewprofile&amp;u=7">jan</a></dt>
    <dd>Wed Jan 28, 2009 11:39 pm</dd> <dd>&nbsp;</dd>
    <dd>Forum: <a href="./viewforum.php?f=3">Q&amp;A</a></dd>
    <dd>Topic: <a href="./viewtopic.php?f=3&amp;t=9">Hello &quot;world&quot;</a></dd></dl>
    <div class="postbody"><h3><a href="./viewtopic.php?p=11#p11">Re: Hello</a></h3></div>'''
    page = ('<body id="phpbb"><h2 class="searchresults-title">Search found 2,643 matches</h2>'
            + post + post.replace('jan</a></dt>\n    <dd>Wed Jan 28', 'jan</a></dt>\n    <dd>Tue Jan 27'))
    info = extract(page)
    assert info['_extractor'] == 'phpBB'
    assert info['uid'] == '7'
    assert info['last_posts_count'] == '2'
    assert info['latest_activity_at'] == 'Wed Jan 28, 2009 11:39 pm'
    assert info['posts_count'] == '2643'
    assert info['forums'] == "['Q&A']"
    assert info['topics'] == '[\'Hello "world"\']'


def test_smf_profile_fixture():
    """SMF labels are localised, so values are read by shape: the posts row is
    "N (x per day)", an "N/A" registration date is dropped, a hidden last visit
    leaves only date + local time + language, and on-site links are not socials."""
    page = '''<div id="basicinfo"><div class="username"><h4>Bob <span class="position">Member</span></h4></div>
    <img class="avatar" src="https://f.example/avatars/1.png">
    <ul><li><a href="https://f.example/index.php?action=pm"><span class="main_icons im_on"></span></a></li>
    <li><a href="https://bob.example/"><span class="main_icons www"></span></a></li>
    <li><a href="https://github.com/bob"><img src="g.png"></a></li></ul>
    <a href="https://f.example/index.php?action=profile;area=showposts;u=42">Show posts</a></div>
    <div id="detailedinfo"><dl class="settings"><dt>Score:</dt><dd>7</dd><dt>Сообщений:</dt><dd>1,726 (0.3 в день)</dd></dl>
    <dl class="settings noborder"><dt>Дата регистрации:</dt><dd>N/A</dd><dt>Время:</dt><dd>19 декабря 2026, 00:03</dd>
    <dt>Язык:</dt><dd>Russian</dd></dl></div>'''
    info = extract(page)
    assert info['_extractor'] == 'SMF profile'
    assert info['uid'] == '42'
    assert info['username'] == 'Bob'
    assert info['role'] == 'Member'
    assert info['website'] == 'https://bob.example/'
    assert info['links'] == "['https://bob.example/', 'https://github.com/bob']"
    assert info['posts_count'] == '1726'
    assert 'created_at' not in info
    assert 'latest_activity_at' not in info


INVISION_FIND = 'https://f.example/index.php?app=core&module=system&controller=ajax&do=findMember&input='
MYBB_GET_USERS = 'https://f.example/xmlhttp.php?action=get_users&query='


def test_invision_find_member_fixture():
    """findMember lists every name containing the query; the queried member is
    the one whose name is the query, read from the request URL. Ids may be
    numbers; letter avatars and the default photo are not pictures of the member."""
    body = json.dumps(separators=(',', ':'), obj=[
        {"id": 1374, "value": "Max", "name": "Max", "extra": "<span style='color:red'>Admins</span>",
         "photo": "https://f.example/uploads/max.jpg"},
        {"id": 4095, "value": "BigMaxim", "name": "BigMaxim", "extra": "Members",
         "photo": "data:image/svg+xml,%3Csvg%3E"},
    ])
    info = extract(body, request_url=INVISION_FIND + 'max')
    assert info['_extractor'] == 'Invision findMember API'
    assert info['uid'] == '1374'
    assert info['username'] == 'Max'
    assert info['role'] == 'Admins'
    assert info['image'] == 'https://f.example/uploads/max.jpg'

    other = json.loads(body)[1:]
    other[0]['photo'] = 'https://f.example/static/resources/core_abc_default_photo.png'
    info = extract(json.dumps(separators=(',', ':'), obj=other), request_url=INVISION_FIND + 'BigMaxim')
    assert info['username'] == 'BigMaxim'
    assert 'image' not in info


def test_invision_find_member_only_exact_match():
    """A prefix or substring match is somebody else: return nothing, and
    nothing either without the URL that says what was asked."""
    body = json.dumps(separators=(',', ':'), obj=[
        {"id": 1, "value": "admin", "name": "admin", "extra": "", "photo": ""},
        {"id": 2, "value": "administrator", "name": "administrator", "extra": "", "photo": ""}])
    assert extract(body, request_url=INVISION_FIND + 'adm') == {}
    assert extract(body) == {}
    assert extract(body, request_url='https://f.example/no-query') == {}
    assert extract(body, request_url=INVISION_FIND + 'ADMIN')['uid'] == '1'


def test_mybb_get_users_fixture():
    """get_users is a prefix search; the queried member is the one whose name is the query."""
    body = '[{"uid":"76","id":"GroznyBorz","text":"GroznyBorz"},{"uid":"330","id":"GroznyBorzYouTube","text":"GroznyBorzYouTube"}]'
    info = extract(body, request_url=MYBB_GET_USERS + 'groznyborz')
    assert info['_extractor'] == 'MyBB get_users API'
    assert info['uid'] == '76'
    assert info['username'] == 'GroznyBorz'
    assert extract(body, request_url=MYBB_GET_USERS + 'GroznyBorzYouTube')['uid'] == '330'
    assert extract('[]', request_url=MYBB_GET_USERS + 'x') == {}


def test_mybb_get_users_only_exact_match():
    body = '[{"uid":"1","id":"admin","text":"admin"},{"uid":"2","id":"administrator","text":"administrator"}]'
    assert extract(body, request_url=MYBB_GET_USERS + 'adm') == {}
    assert extract(body) == {}
    assert extract(body, request_url=MYBB_GET_USERS + 'Big+Admin') == {}
    spaced = '[{"uid":"9","id":"Big Admin","text":"Big Admin"}]'
    assert extract(spaced, request_url=MYBB_GET_USERS + 'big+admin')['uid'] == '9'


def test_mybb_get_users_ignores_other_select2_answers():
    """The flags are generic select2 keys. A plain select2 list has no uid and
    fails the anchored regex; one with a uid but a numeric id passes it, and
    the exact-name check is what keeps a stranger's id out."""
    url = MYBB_GET_USERS + 'admin'
    assert 'uid' not in extract('[{"id":"admin","text":"admin"},{"id":"administrator","text":"administrator"}]', request_url=url)
    assert 'uid' not in extract('[{"uid":"5","id":"5","text":"admin"}]', request_url=url)


def test_flarum_user_fixture():
    """Older Flarum builds inline the payload in app.load(...); group names come
    from the included resources; a page whose document is not a user yields nothing."""
    doc = {
        "apiDocument": {
            "data": {"type": "users", "id": "7", "attributes": {
                "username": "jan", "displayName": "Jan V", "avatarUrl": "https://f.example/a.png",
                "joinTime": "2020-01-02T03:04:05+00:00", "commentCount": 12, "discussionCount": 3},
                "relationships": {"groups": {"data": [{"type": "groups", "id": "4"}]}}},
            "included": [{"type": "groups", "id": "4", "attributes": {"nameSingular": "Mod"}},
                         {"type": "groups", "id": "1", "attributes": {"nameSingular": "Admin"}}]}}
    page = ('<html><script>flarum.core.app.load(' + json.dumps(doc, separators=(',', ':'))
            + ');flarum.core.app.bootExtensions(flarum.extensions);</script></html>')
    info = extract(page)
    assert info['_extractor'] == 'Flarum user'
    assert info['uid'] == '7'
    assert info['fullname'] == 'Jan V'
    assert info['posts_count'] == '12'
    assert info['topics_count'] == '3'
    assert info['groups'] == "['Mod']"

    doc['apiDocument']['data'] = {"type": "discussions", "id": "1", "attributes": {}}
    page = ('<script id="flarum-json-payload" type="application/json">'
            + json.dumps(doc, separators=(',', ':')) + '</script>"type":"users"')
    assert extract(page).get('_extractor') != 'Flarum user'


def test_xenforo_unrewritten_urls_and_date_order():
    """A board without URL rewriting links index.php?members/<name>.<id>/ and
    index.php?search/member&user_id=; a theme may put "Last seen" (<dd dir="auto">)
    before "Joined" (plain <dd>); a relative avatar is made absolute."""
    page = '''<html id="XF"><meta property="og:url" content="https://f.example/index.php?members/jan.42/" />
    <img src="/data/avatars/l/0/42.jpg?1" class="avatar-u42-l">
    <span class="username" data-user-id="42">Jan</span>
    <dl><dt>Last seen</dt><dd dir="auto"><time class="u-dt" datetime="2026-10-11T18:51:58+0100">x</time></dd></dl>
    <dl><dt>Joined</dt><dd><time class="u-dt" datetime="2020-12-11T01:43:17+0000">y</time></dd></dl>
    <dl><dt>Messages</dt><dd><a href="/index.php?search/member&amp;user_id=42"> 1,172 </a></dd></dl>'''
    info = extract(page)
    assert info['_extractor'] == 'XenForo'
    assert info['uid'] == '42'
    assert info['username'] == 'jan'
    assert info['created_at'] == '2020-12-11T01:43:17+0000'
    assert info['latest_activity_at'] == '2026-10-11T18:51:58+0100'
    assert info['posts_count'] == '1172'
    assert info['image'] == 'https://f.example/data/avatars/l/0/42.jpg?1'


def test_discuz_space_fixture():
    """Discuz! labels are localised: the id comes off the send-PM link, counters
    off the links they wrap, dates are the YYYY-M-D values of #pbbs in order;
    a page whose links name two members yields nothing."""
    page = '''<div id="uhd"><a href="home.php?mod=spacecp&amp;ac=friend&amp;op=add&amp;uid=7" id="a_friend_li_7">+</a>
    <a href="home.php?mod=spacecp&amp;ac=pm&amp;touid=7" id="a_sendpm_7">PM</a>
    <div class="icn avt"><img src="https://f.example/uc_server/avatar.php?uid=7&size=small" /></div>
    <h2 class="mt"> jan</h2></div>
    <a href="home.php?mod=space&amp;uid=7&amp;do=friend&amp;view=me&amp;from=space">好友数 3</a>
    <a href="home.php?mod=space&uid=7&do=thread&view=me&type=reply&from=space">回帖数 1620</a>
    <a href="home.php?mod=space&uid=7&do=thread&view=me&type=thread&from=space">主题数 12</a>
    <a href="home.php?mod=spacecp&amp;ac=usergroup&amp;gid=10">新手上路</a>
    <ul id="pbbs" class="pf_l"><li><em>在线时间</em>46 小时</li><li><em>注册时间</em>2022-9-24 11:40</li>
    <li><em>最后访问</em>2026-12-6 17:54</li></ul>'''
    info = extract(page)
    assert info['_extractor'] == 'Discuz! space'
    assert info['uid'] == '7'
    assert info['username'] == 'jan'
    assert info['image'] == 'https://f.example/uc_server/avatar.php?uid=7&size=small'
    assert info['friends_count'] == '3'
    assert info['replies_count'] == '1620'
    assert info['topics_count'] == '12'
    assert info['groups'] == "['新手上路']"
    assert info['created_at'] == '2022-9-24 11:40'
    assert info['latest_activity_at'] == '2026-12-6 17:54'

    assert 'uid' not in extract(page.replace('id="a_sendpm_7"', 'id="a_sendpm_8"'))


def test_vbulletin3_profile_stats():
    """vB3: name is the h1's own text (not the status text or a template comment),
    title is the h2, posts open the first statistics group, the timed value of the
    next group is the last activity and the dated one the join date."""
    page = '''<html>vBulletin<td id="username_box"><h1>Shadow <!-- BEGIN TEMPLATE: x --><span class="smallfont">Shadow is offline</span></h1>
    <h2>Coder</h2></td><a href="member.php?u=1">x</a><script>var RELPATH = "member.php?u=1";</script>
    <fieldset class="statistics_group"><ul><li><span class="shade">Всего сообщений:</span> 1,051</li>
    <li><span class="shade">Сообщений в день:</span> 0.01</li></ul></fieldset>
    <fieldset class="statistics_group"><ul><li><span class="shade">Последняя активность:</span> 24.05.2026 <span class="time">06:15</span></li>
    <li><span class="shade">Регистрация:</span> 22.11.2015</li><li><span class="shade">Реферралы:</span> 3</li></ul></fieldset></html>'''
    info = extract(page)
    assert info['_extractor'] == 'vBulletinEngine'
    assert info['uid'] == '1'
    assert info['username'] == 'Shadow'
    assert info['role'] == 'Coder'
    assert info['posts_count'] == '1051'
    assert info['created_at'] == '22.11.2015'
    assert info['latest_activity_at'] == '24.05.2026 06:15'


def test_vbulletin4_profile_stats():
    """vB4: stats are dl rows grouped under h5 headings; old vB3.0-3.6 pages name
    the member in the tcat heading."""
    page = '''<html>vBulletin<span id="userinfo"><span class="member_username">Brainiac</span><span class="usertitle">Lid</span></span>
    <div id="view-stats"><h5>Totaal</h5><dl class="blockrow stats"><dt>Totaal aantal reacties</dt><dd> 23</dd></dl>
    <dl class="blockrow stats"><dt>Berichten per dag</dt><dd> 0,44</dd></dl><h5>Algemeen</h5>
    <dl class="blockrow stats"><dt>Laatst actief</dt><dd> Vandaag <span class="time">17:20</span></dd></dl>
    <dl class="blockrow stats"><dt>Lid sinds</dt><dd> 27-10-2026</dd></dl></div></html>'''
    info = extract(page)
    assert info['username'] == 'Brainiac'
    assert info['role'] == 'Lid'
    assert info['posts_count'] == '23'
    assert info['created_at'] == '27-10-2026'
    assert info['latest_activity_at'] == 'Vandaag 17:20'

    old = '<html>vBulletin<table><tr><td class="tcat">Просмотр профиля<span class="normal">: Izzi</span></td></tr></table></html>'
    assert extract(old)['username'] == 'Izzi'


def test_phpbb_subsilver2_memberlist():
    """subsilver2 member list filtered by name: fixed columns, one member row;
    a page without the member-list sort headers is not read."""
    header = '<a href="./memberlist.php?username=Bionic&amp;mode=&amp;sk=c&amp;sd=d">Registriert</a><a href="./ucp.php?mode=login">x</a>'
    row = '''<tr class="row2"> <td class="gen">&nbsp;1&nbsp;</td>
    <td class="genmed"><a href="./memberlist.php?mode=viewprofile&amp;u=7&amp;sid=x" class="username-coloured">Bionic</a></td>
    <td class="genmed">&nbsp;Fr Feb 17, 2006 18:05&nbsp;</td> <td class="gen">1.207</td>
    <td class="gen"><img src="./images/ranks/admin.gif" alt="Site Admin" title="Site Admin" /></td>
    <td class="gen">&nbsp;</td> <td class="gen">&nbsp;</td>
    <td class="gen">&nbsp;<a href="http://www.photo-reichmann.de"><img src="icon_contact_www.gif" /></a>&nbsp;</td> </tr>'''
    info = extract(header + row)
    assert info['_extractor'] == 'phpBB (subsilver2)'
    assert info['uid'] == '7'
    assert info['username'] == 'Bionic'
    assert info['created_at'] == 'Fr Feb 17, 2006 18:05'
    assert info['posts_count'] == '1207'
    assert info['role'] == 'Site Admin'
    assert info['website'] == 'http://www.photo-reichmann.de'
    assert extract(header.replace('sk=c', 'sk=a') + row) == {}


def test_scheme_names_are_unique():
    """No two schemes may share a name.

    **Check:** `schemes` is a dict literal, so a repeated key silently replaces
    the earlier entry and the scheme above it stops existing. That is how the
    ld+json Snapchat scheme died behind a stale __NEXT_DATA__ copy of itself:
    the file had 273 entries and the dict 272, and nothing failed until the
    live page changed shape (#338). The runtime dict cannot show this -- the duplicate
    is already gone from it -- so the source is parsed instead.
    """
    import ast
    from collections import Counter
    from pathlib import Path

    source = (Path(__file__).parent.parent / 'socid_extractor' / 'schemes.py').read_text(encoding='utf-8')
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Assign)
            and getattr(node.targets[0], 'id', '') == 'schemes'
            and isinstance(node.value, ast.Dict)
        ):
            names = [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
            duplicates = [name for name, count in Counter(names).items() if count > 1]
            assert not duplicates, f'duplicate scheme names: {duplicates}'
            return
    raise AssertionError('the schemes dict literal was not found in schemes.py')


def test_partyflock_user_fixture():
    """Dutch dates become ISO; a profile without a region keeps the city alone."""
    page = '''<meta property="og:image" content="https://static.partyflock.nl/logo.png" />
    <h1 itemprop="name" class="nowrap"><a rel="me" href="/user/42:Jan">Jan</a></h1>
    <tbody itemprop="address"><tr><td class="field">Woonplaats</td><td><span itemprop="addressLocality">
    <a href="/city/1:Amsterdam">Amsterdam</a></span></td></tr></tbody>
    <tr><td class="field">Lid sinds</td><td>3 maart 2010 08:15</td></tr>
    <tr><td class="field">Laatst hier</td><td><b>1 januari 2026 09:05</b></td></tr>
    <tr><td class="right"><a href="/user/42/archive#archive">7</a></td><td class="tsep">&middot;</td>
    <td><a href="/user/42/archive#archive">evenementen bezocht</a></td></tr>'''
    info = extract(page)
    assert info['_extractor'] == 'Partyflock user'
    assert info['uid'] == '42'
    assert info['location'] == 'Amsterdam'
    assert info['created_at'] == '2010-03-03 08:15'
    assert info['latest_activity_at'] == '2026-01-01 09:05'
    assert info['partyflock_events_count'] == '7'


def test_partyflock_user_without_events():
    """The events row is only there for members who attended one."""
    page = '''<img src="https://static.partyflock.nl/logo.png" />
    <h1 itemprop="name" class="nowrap"><a rel="me" href="/user/43:Piet">Piet</a></h1>
    <tr><td class="field">Lid sinds</td><td>3 maart 2010 08:15</td></tr>'''
    info = extract(page)
    assert info['uid'] == '43'
    assert info['created_at'] == '2010-03-03 08:15'
    assert 'partyflock_events_count' not in info


def test_newsifier_user_fixture():
    """The id comes from the member's own comment; a member without comments
    still gives the name from the ProfilePage block."""
    ld = ('<script type="application/ld+json">{"@type":["Person","ProfilePage"],'
          '"mainEntity":{"@type":"Person","name":"Jan","url":"https://example.nl/user/Jan"}}</script>')
    comments = ('self.__next_f.push([1,"{\\"initialComments\\":[{\\"id\\":9,\\"username\\":\\"Jan\\",'
                '\\"user_id\\":77,\\"user_likes\\":12,\\"created_at\\":\\"2026-12-21T16:19:50.000Z\\"}]}"])')
    info = extract('<script src="https://newsifier.nl/js/script.js"></script>' + ld + comments)
    assert info['_extractor'] == 'Newsifier user'
    assert info['uid'] == '77'
    assert info['likes_count'] == '12'
    assert info['latest_activity_at'] == '2026-12-21T16:19:50.000Z'

    quiet = extract('<script src="https://newsifier.nl/js/script.js"></script>' + ld
                    + 'self.__next_f.push([1,"{\\"initialComments\\":[]}"])')
    assert quiet['username'] == 'Jan'
    assert 'uid' not in quiet


def test_pepper_user_fixture():
    """Join date is a Unix time; stats come from userStats."""
    state = {'pagination': {'routeName': 'user.profile.show'},
             'user': {'userId': '7', 'username': 'Jan', 'createdAt': 1414079300, 'title': None,
                      'isUserProfileHidden': True, 'avatar': {},
                      'userStats': {'activeDealsCount': 3, 'commentCount': 4, 'likeCount': 5,
                                    'followerCount': 6, 'badgeCount': 2}}}
    info = extract('<script>window.__INITIAL_STATE__ = %s;</script>' % json.dumps(state))
    assert info['_extractor'] == 'Pepper user'
    assert info['uid'] == '7'
    assert info['created_at'] == '2014-10-23 15:48:20 UTC'
    assert info['is_private'] == 'True'
    assert info['pepper_deals_count'] == '3'
    assert 'image' not in info and 'role' not in info


def test_pixelfed_profile_fixture():
    """Newer Pixelfed keeps the id only in the avatar path; a default avatar is dropped."""
    page = '''<meta name="csrf-token" content="x"><meta property="og:type" content="profile">
    <meta property="og:title" content="Jan Jansen (@jan@pixel.example)">
    <meta property="og:description" content="1,204 Posts, 3 Following, 45 Followers · Fotograaf">
    <meta property="og:image" content="https://pixel.example/storage/avatars/000/000/000/000/000/001/7/a_avatar.jpg?v=1">'''
    info = extract(page)
    assert info['_extractor'] == 'Pixelfed profile'
    assert info['uid'] == '17'
    assert info['username'] == 'jan'
    assert info['fullname'] == 'Jan Jansen'
    assert info['posts_count'] == '1204'
    assert info['follower_count'] == '45'
    assert info['bio'] == 'Fotograaf'
    default = page.replace('storage/avatars/000/000/000/000/000/001/7/a_avatar.jpg', 'storage/avatars/default.jpg')
    info = extract(default)
    assert 'uid' not in info
    assert 'image' not in info


def test_pixelfed_profile_ignores_mastodon():
    """Mastodon has the same og title shape but no Laravel csrf meta."""
    page = '''<meta property="og:type" content="profile">
    <meta property="og:title" content="Jan Jansen (@jan@social.example)">
    <meta property="og:description" content="1 Posts, 3 Following, 45 Followers">'''
    assert extract(page).get('_extractor') != 'Pixelfed profile'


def test_escapetalk_profile_fixture():
    """The join date is day-month-year."""
    page = '''<link rel="canonical" href="https://escapetalk.nl/profiel/jan"/>
    <div class="title"> <h1>Jan</h1> </div>
    <div class="item-category"> <h3>Lid sinds</h3> <p>05-03-2021</p> </div>
    <p class="label"> <i class="fas fa-door-closed"></i> 12
        kamers gespeeld </p>
    <p class="label"> <i class="fas fa-comment"></i> 4 reviews </p>'''
    info = extract(page)
    assert info['_extractor'] == 'Escapetalk profile'
    assert info['created_at'] == '2021-03-05'
    assert info['escapetalk_rooms_count'] == '12'
    assert info['reviews_count'] == '4'


def test_frfans_profile_fixture():
    """The join date is written out in Dutch. The last-online datetime is the
    same hardcoded date for every member, so it is not reported."""
    page = '''<title>Profiel jan - FR-Fans.nl</title> <h1 class="header lh-1"> jan </h1>
    <time class="small" datetime="2018-10-28">Laatst online 1 week geleden </time>
    <span class="small"> Lid sinds </span> </div> <div class="col-auto">
    <time class="small" datetime="3 maart 2019"> 3 maart 2019 </time>'''
    info = extract(page)
    assert info['_extractor'] == 'FR-Fans profile'
    assert 'latest_activity_at' not in info
    assert info['created_at'].startswith('2019-03-03')


def test_bierista_profile_fixture():
    page = '''<link rel="canonical" href="https://bierista.nl/profiles/jan.jansen" />
    <h1>Jan Jansen <small>Utrecht, Nederland</small></h1> <strong>Bierista</strong> -
    <span>2 Badges</span> - <span>150 Biercoins</span> - <span>1 Review</span> </div>'''
    info = extract(page)
    assert info['_extractor'] == 'Bierista profile'
    assert info['username'] == 'jan.jansen'
    assert info['badge_count'] == '2'
    assert info['bierista_coins'] == '150'
    assert info['reviews_count'] == '1'


def test_phpbb_profile_canonical_fallback_fixture():
    """Without the author search link the id comes from the canonical URL."""
    page = '''<link rel="canonical" href="https://forum.example/memberlist.php?mode=viewprofile&amp;u=42">
    <body id="phpbb"><a href="./memberlist.php?mode=viewprofile&u=42">x</a>
    <dl class="left-box details profile-details"> <dt>Gebruikersnaam:</dt> <dd> <span>Jan</span> </dd> </dl>
    <dl class="details"> </dl>
    <dl class="details"> <dt>Lid geworden op:</dt> <dd>ma 1 jan 2018, 10:00</dd>
    <dt>Aantal berichten:</dt> <dd>15 <br />(0.1% van alle berichten)</dd> </dl>'''
    info = extract(page)
    assert info['_extractor'] == 'phpBB'
    assert info['uid'] == '42'
    assert info['username'] == 'Jan'
    assert info['created_at'] == 'ma 1 jan 2018, 10:00'
    assert info['posts_count'] == '15'


def test_phpbb_profile_skips_commented_rows():
    """A row a skin comments out is not read as the member's name."""
    page = '''<link rel="canonical" href="https://forum.example/memberlist.php?mode=viewprofile&amp;u=42">
    <body id="phpbb"><a href="./memberlist.php?mode=viewprofile&u=42">x</a>
    <dl class="left-box details profile-details"> <!--<dt>Rang:</dt> <dd>Lid</dd>-->
    <dt>Gebruikersnaam:</dt> <dd class="flex"> <span>Jan</span> </dd> </dl>'''
    assert extract(page).get('username') == 'Jan'
def test_parse_sends_the_user_agent_a_scheme_asks_for(monkeypatch):
    """chess.com's API and Snapchat 403 a browser User-Agent from a
    non-browser client; parse() sends theirs by default, a caller's wins."""
    from socid_extractor import main
    from socid_extractor.schemes import BOT_USER_AGENT

    sent = []

    class Response:
        text, status_code = '', 200

    monkeypatch.setattr('requests.get', lambda url, headers, **kw: sent.append(headers) or Response())

    for url in ('https://api.chess.com/pub/player/john', 'https://www.snapchat.com/@teamsnapchat',
                'https://snapchat.com/add/x'):
        main.parse(url)
        assert sent[-1]['User-Agent'] == BOT_USER_AGENT, url
        assert sent[-1]['accept'] == main.HEADERS['accept']

    for url in ('https://www.chess.com/member/john', 'https://notsnapchat.com/@x', 'https://example.com/'):
        main.parse(url)
        assert sent[-1]['User-Agent'] == main.HEADERS['User-Agent'], url

    main.parse('https://api.chess.com/pub/player/john', headers={'User-Agent': 'mine'})
    assert sent[-1]['User-Agent'] == 'mine'


def test_chess_com_and_snapchat_mutations_carry_the_user_agent():
    """maigret fetches the mutated URLs itself, with the mutation's headers."""
    from socid_extractor.schemes import BOT_USER_AGENT

    for url, target in (('https://www.chess.com/member/john', 'https://api.chess.com/pub/player/john'),
                        ('https://www.snapchat.com/add/teamsnapchat', 'https://www.snapchat.com/@teamsnapchat')):
        mutations = [h for u, h in mutate_url(url) if u == target]
        assert mutations and all(h.get('User-Agent') == BOT_USER_AGENT for h in mutations), url


def test_xenforo_username_without_title_or_badge():
    """The member title in the next blurb and a badge inside the username
    element stay out of the name; styling wrappers are skipped."""
    head = '<meta property="og:url" content="https://f.example/members/jan.42/" /><div data-user-id="42"></div>'
    link = ('<h1 class="memberHeader-name"><a href="/members/jan.42/" class="username" dir="auto">Jan</a></h1>'
            '<div class="memberHeader-blurb"><span class="userTitle">New member</span></div>')
    badge = ('<h1 class="memberHeader-name"><span class="username " data-user-id="42">jan'
             '<span class="hh-emailVerified" title="verified">&#10003;</span></span></h1>')
    styled = ('<h1 class="memberHeader-name"><span class="username" data-user-id="42">'
              '<span class="username--style3">Jan &amp; co</span></span></h1>')
    assert extract(head + link)['username'] == 'Jan'
    assert extract(head + badge)['username'] == 'jan'
    assert extract(head + styled)['username'] == 'Jan & co'


def _instagram_page(*records, description='1,234 Followers, 56 Following, 7,890 Posts - See Instagram photos and videos'):
    payload = {"require": [["ScheduledServerJS", "handle", None, [{"__bbox": {"require": [
        ["RelayPrefetchedStreamCache", "next", [], ["adp_PolarisProfileQuery", {"__bbox": {"complete": True, "result": {
            "data": {"xig_user_by_username": record}}}}]] for record in records]}}]]]}
    return ('<meta property="og:type" content="profile" />'
            '<meta property="al:ios:url" content="instagram://user?username=jan" />'
            f'<meta property="og:description" content="{description}" />'
            f'<script type="application/json" nonce="x" data-sjs>{json.dumps(payload)}</script>')


def test_instagram_profile_page_fixture():
    """The logged-out profile page preloads the user as xig_user_by_username;
    a timeline record under the same key (no username) comes first on some
    pages. The user id is pk, not id."""
    user = {"pk": "4242", "id": "17841400000000001", "username": "jan", "full_name": "Jan Jansen",
            "biography": "Fotograaf", "profile_pic_url": "https://scontent.cdninstagram.com/jan.jpg",
            "is_private": False, "is_verified": True, "follower_count": 1234, "following_count": 56,
            "bio_links": [{"url": "https://jan.example/", "title": "site"}, {"url": "", "title": "empty"}]}
    info = extract(_instagram_page({"pk": "4242", "id": "17841400000000001", "polaris_ordered_timeline_connection": {}}, user))
    assert info['_extractor'] == 'Instagram'
    assert info['username'] == 'jan'
    assert info['fullname'] == 'Jan Jansen'
    assert info['id'] == '4242'
    assert info['bio'] == 'Fotograaf'
    assert info['image'] == 'https://scontent.cdninstagram.com/jan.jpg'
    assert info['links'] == "['https://jan.example/']"
    assert info['is_private'] == 'False'
    assert info['is_verified'] == 'True'
    assert info['follower_count'] == '1234'
    assert info['following_count'] == '56'
    assert info['post_count'] == '7890'

    # a description in another language: no post count, the rest stays
    info = extract(_instagram_page(user, description='1.234 volgers, 56 volgend, 7.890 berichten'))
    assert info['username'] == 'jan'
    assert 'post_count' not in info


def test_instagram_profile_page_without_user():
    """Instagram's error shell (missing user, login wall) has no user record."""
    assert extract(_instagram_page({"pk": "1", "polaris_ordered_timeline_connection": {}})) == {}


def test_discogs_user_page_fixture():
    """Discogs user page: counters are read off the link they sit in, the
    profile_bio items by shape ("Joined on ..." vs. location), staff off the label."""
    page = '''<link href="https://st.discogs.com/x/dst/css/main.css">
    <style type="text/css">
            #user_header {
                background-image: url('https://i.discogs.com/banner.jpeg');
            }
    </style>
    <section aria-label="User">
        <div id="user_header" class="image_uploaded image_enabled " data-banner-id="464777" data-username="teo">
            <a href="/user/teo" class="user_avatar expand-image" data-large-avatar="https://i.discogs.com/avatar.jpeg">
                <img src="https://i.discogs.com/avatar-small.jpeg" alt="teo" /></a>
            <div class="profile_username ">
                <span class="profile_icons"><h1><a href="/user/teo">teo</a></h1>
                <span class="text_label text_label_staff">Staff</span></span>
                <span class="real_name" title="Kevin Lewandowski">Kevin Lewandowski</span>
            </div>
            <ul role="list" class="profile_sections list_no_style user_profile">
                <li><a href="/contributions?user=teo">Contributed <small class="facet_count facet_list_count"> 433 </small></a></li>
                <li><a href="/user/teo/collection?header=1">In Collection <small class="facet_count facet_list_count"> 1,604 </small></a></li>
                <li><a href="/wantlist?user=teo">In Wantlist <small class="facet_count facet_list_count"> 463 </small></a></li>
            </ul>
        </div>
    </section>
    <ul class="list_no_style profile_bio">
        <li>Portland, Oregon, USA</li>
        <li>Joined on October 12, 2000</li>
    </ul>
    <div class="user_content push_down">Discogs founder.<br><br>Help Center.</div>'''
    info = extract(page)
    assert info['_extractor'] == 'Discogs user page'
    assert info['username'] == 'teo'
    assert info['fullname'] == 'Kevin Lewandowski'
    assert info['is_employee'] == 'True'
    assert info['image'] == 'https://i.discogs.com/avatar.jpeg'
    assert info['image_bg'] == 'https://i.discogs.com/banner.jpeg'
    assert info['location'] == 'Portland, Oregon, USA'
    assert info['created_at'] == '2000-10-12 00:00:00 UTC'
    assert info['bio'] == 'Discogs founder.\nHelp Center.'
    assert info['discogs_contributions_count'] == '433'
    assert info['discogs_collection_count'] == '1604'
    assert info['discogs_wantlist_count'] == '463'
    assert 'discogs_lists_count' not in info


def test_pexels_user_fixture():
    """Pexels: the profile is props.pageProps.user.attributes of __NEXT_DATA__."""
    attributes = {
        'id': 1236348, 'first_name': 'Jessica', 'last_name': 'Wen', 'username': 'Jess',
        'instagram': 'jesswen', 'twitter': None, 'youtube': 'https://youtube.com/@jess', 'tiktok': None,
        'website': 'https://jess.example', 'bio': 'Photos.', 'location': 'Toronto',
        'approved_uploads_last_30_days': 0, 'image_views_all_time': 34670, 'followers_count': 3,
        'followings_count': 1, 'staff': False, 'photos_count': 4, 'media_count': 5,
        'avatar': {'small': 'https://images.pexels.com/s.jpeg', 'medium': 'https://images.pexels.com/m.jpeg'},
    }
    next_data = json.dumps({'props': {'pageProps': {'user': {'id': '1236348', 'attributes': attributes}}}})
    page = ('<link rel="canonical" href="https://www.pexels.com/@jess/">'
            '<script id="__NEXT_DATA__" type="application/json">' + next_data + '</script>')
    info = extract(page)
    assert info['_extractor'] == 'Pexels user'
    assert info['uid'] == '1236348'
    assert info['username'] == 'Jess'
    assert info['fullname'] == 'Jessica Wen'
    assert info['instagram_username'] == 'jesswen'
    assert info['links'] == "['https://youtube.com/@jess']"
    assert info['image'] == 'https://images.pexels.com/m.jpeg'
    assert info['views_count'] == '34670'
    assert info['posts_count'] == '5'
    assert 'twitter_username' not in info


def test_kickstarter_profile_fixture():
    """Kickstarter: name from the kickstarter:name meta tag, slug from og:url."""
    page = '''<meta property="og:url" content="https://www.kickstarter.com/profile/zhovner"/>
    <meta property="kickstarter:name" content="Pavel Zhovner"/>
    <div class="NS_users__profile ratio-16-9"><div class="center" id="profile_avatar">
      <img class="avatar-image" alt="" src="https://i.kickstarter.com/assets/avatar.jpg?width=160" /></div>
    <div class="profile_bio center mb6"><h2>Pavel Zhovner</h2>
      <p><span class="backed"> Backed 2 projects </span></p>
      <div data-badges="[{&quot;name&quot;:&quot;Superbacker&quot;}]" id="react-profile-badges"></div></div></div>'''
    info = extract(page)
    assert info['_extractor'] == 'Kickstarter profile'
    assert info['username'] == 'zhovner'
    assert info['fullname'] == 'Pavel Zhovner'
    assert info['image'] == 'https://i.kickstarter.com/assets/avatar.jpg?width=160'
    assert info['kickstarter_backed_count'] == '2'
    assert info['badges_list'] == "['Superbacker']"


def test_kickstarter_creator_profile_fixture():
    """A creator's profile: the badges are bare slugs, and the avatar block has
    class="center creator"."""
    page = '''<meta property="og:url" content="https://www.kickstarter.com/profile/janmaker"/>
    <meta property="kickstarter:name" content="Jan Maker"/>
    <div class="NS_users__profile ratio-16-9"><div class="grid-col-12">
    <div class="center creator" id="profile_avatar">
    <img class="avatar-image do-not-visually-track" alt="" style="height: auto;" src="https://i.kickstarter.com/assets/jan.jpeg?width=220&amp;height=220" width="220" height="220" />
    </div>
    <div class="profile_bio center mb6"><h2>Jan Maker</h2>
      <p><span class="backed">
    Backed 91 projects
    </span></p>
      <div data-badges="[&quot;repeat-creator&quot;]" id="react-profile-badges"></div></div></div></div>'''
    info = extract(page)
    assert info['_extractor'] == 'Kickstarter profile'
    assert info['username'] == 'janmaker'
    assert info['image'] == 'https://i.kickstarter.com/assets/jan.jpeg?width=220&height=220'
    assert info['kickstarter_backed_count'] == '91'
    assert info['badges_list'] == "['repeat-creator']"


def test_genius_user_fixture():
    """Genius: the user record is preloaded into a data-preload_data attribute;
    the site's default avatar and banner are not reported as the user's."""
    user = {
        'id': 6206, 'login': 'lenny', 'name': 'lenny', 'about_me_summary': '', 'iq': 34,
        'avatar': {'medium': {'url': 'https://assets.genius.com/images/default_cover_image.png'}},
        'header_image_url': 'https://assets.genius.com/images/default_banner.png',
        'human_readable_role_for_display': 'Editor', 'is_verified': False,
        'followers_count': 2, 'followed_users_count': 3,
        'stats': {'annotations_count': 1, 'comments_count': 4, 'forum_posts_count': 5, 'answers_count': 0},
    }
    preload = json.dumps({'user': user}).replace('"', '&quot;')
    page = ('<link href="https://images.genius.com/x.png">'
            '<preload-content data-preload_data="' + preload + '"></preload-content>'
            '<div class="profile_identity u-bottom_margin"><h1>@lenny</h1></div>')
    info = extract(page)
    assert info['_extractor'] == 'Genius user'
    assert info['uid'] == '6206'
    assert info['username'] == 'lenny'
    assert info['role'] == 'Editor'
    assert info['reputation'] == '34'
    assert info['genius_annotations_count'] == '1'
    assert 'fullname' not in info
    assert 'image' not in info
    assert 'image_bg' not in info


def test_speedrun_user_fixture():
    """Speedrun.com: props.pageProps.summary of __NEXT_DATA__; timestamps are
    {seconds, nanos}, and of the social connections only URLs are kept."""
    summary = {
        'user': {'id': 'pj0rkpwj', 'name': '3Tau', 'areaId': 'us/sc', 'pronouns': ['he/him'],
                 'signedUpAt': {'seconds': 1554519837, 'nanos': 0},
                 'lastOnlineAt': {'seconds': 1729923987, 'nanos': 0},
                 'staticAssets': [{'assetType': 'icon', 'path': '/static/user/pj0rkpwj/icon.png'},
                                  {'assetType': 'image', 'path': '/static/user/pj0rkpwj/image.png?v=1'}]},
        'userProfile': {'bio': 'hi'},
        'userStats': {'followers': 1, 'runs': 10, 'commentsPosted': 5, 'threadsCreated': 1},
        'userSocialConnectionList': [{'networkId': 5, 'value': '3Tau#1462'},
                                     {'networkId': 31, 'value': 'https://kennethsweezy.com'}],
    }
    page = ('<script id="__NEXT_DATA__" type="application/json">'
            + json.dumps({'props': {'pageProps': {'summary': summary}}}) + '</script>')
    info = extract(page)
    assert info['_extractor'] == 'Speedrun.com user'
    assert info['uid'] == 'pj0rkpwj'
    assert info['username'] == '3Tau'
    assert info['image'] == 'https://www.speedrun.com/static/user/pj0rkpwj/image.png?v=1'
    assert info['created_at'] == '2019-04-06 03:03:57 UTC'
    assert info['latest_activity_at'] == '2024-10-26 06:26:27 UTC'
    assert info['speedrun_runs_count'] == '10'
    assert info['topics_count'] == '1'
    assert info['links'] == "['https://kennethsweezy.com']"


def test_bandcamp_fan_fixture():
    """Bandcamp: a fan page carries the profile in the HTML-escaped data-blob of
    #pagedata; the avatar URL is built from photo.image_id."""
    blob = json.dumps({
        'fan_data': {'fan_id': 161, 'username': 'alex', 'name': 'Alex', 'bio': 'Yacht Racht',
                     'location': 'Sydney, Australia', 'website_url': '', 'photo': {'image_id': 15737555},
                     'followers_count': 75, 'following_fans_count': 18, 'following_bands_count': 324,
                     'fav_genre': 'Alternative'},
        'collection_count': 409,
    }).replace('"', '&quot;')
    page = ('<link href="https://s4.bcbits.com/client-bundle/x.css">'
            '<div id="pagedata" data-blob="' + blob + '"></div>')
    info = extract(page)
    assert info['_extractor'] == 'Bandcamp fan'
    assert info['uid'] == '161'
    assert info['username'] == 'alex'
    assert info['location'] == 'Sydney, Australia'
    assert info['image'] == 'https://f4.bcbits.com/img/0015737555_10.jpg'
    assert info['following_count'] == '18'
    assert info['bandcamp_following_artists_count'] == '324'
    assert info['bandcamp_collection_count'] == '409'
    assert 'website' not in info


def _vinted_search_page(searched, users):
    payload = json.dumps('29:' + json.dumps(['$', '$Le4', None, {'data': {'users': users}}], separators=(',', ':')))
    return ('<link rel="canonical" href="https://www.vinted.nl/member/general/search"/>'
            '<input id="search_text" data-testid="search-text--input" name="search_text" value="%s"/>'
            '<script>self.__next_f.push([1,%s])</script>' % (searched, payload))


def test_vinted_member_search_takes_exact_login():
    """The search matches by prefix; only the searched login is read, whatever its case."""
    users = [
        {'id': 11, 'login': 'jansen', 'photoUrl': None, 'feedbackReputation': 1, 'feedbackCount': 3,
         'isBusiness': False, 'businessAccountName': '$undefined'},
        {'id': 12, 'login': 'Jan', 'photoUrl': 'https://images1.vinted.net/t/x.jpeg', 'feedbackReputation': 0.96,
         'feedbackCount': 25, 'isBusiness': True, 'businessAccountName': 'Jan Tweedehands'},
    ]
    info = extract(_vinted_search_page('jan', users))
    assert info['_extractor'] == 'Vinted member search'
    assert info['uid'] == '12'
    assert info['username'] == 'Jan'
    assert info['fullname'] == 'Jan Tweedehands'
    assert info['rating'] == '4.8'
    assert info['reviews_count'] == '25'
    assert info['url'] == 'https://www.vinted.nl/member/12'


def test_vinted_member_search_without_exact_login():
    users = [{'id': 11, 'login': 'jansen', 'feedbackReputation': 1, 'feedbackCount': 3,
              'isBusiness': False, 'businessAccountName': '$undefined'}]
    assert extract(_vinted_search_page('jan', users)) == {}
    assert extract(_vinted_search_page('jan', [])) == {}


def test_openstreetmap_user_without_edits():
    """OpenStreetMap: "No activity yet" is not a date."""
    page = (
        '<body class="users users-show"><div class="content-heading bg-body-secondary"><h1>jo</h1>'
        '<dl><dd class="list-inline-item">March 10, 2018</dd><dd class="list-inline-item">%s</dd></dl>'
        '<div class="content-body"><turbo-frame id="user_42_heatmap"></turbo-frame></div></body>')
    info = extract(page % 'No activity yet')
    assert info['uid'] == '42'
    assert info['username'] == 'jo'
    assert info['created_at'].startswith('2018-03-10')
    assert 'latest_activity_at' not in info
    assert extract(page % 'September 15, 2026')['latest_activity_at'].startswith('2026-09-15')


def test_my_mail_makes_no_request_of_its_own(monkeypatch):
    """
    Verifies the **My Mail.ru** scheme reads the page it was given and nothing else.

    **Check:** no socket is opened, and `mail_uid` comes from the page's own `auId`.
    It used to be looked up on appsmail.ru over plain HTTP, outside the caller's proxy.
    """
    import socket

    def refuse(*args, **kwargs):
        raise AssertionError('extract() opened a connection')

    monkeypatch.setattr(socket, 'getaddrinfo', refuse)
    page = """<a href="https://my.mail.ru/"></a>
<script type="text/plain" data-mru-fragment="models/user/journal">
	{
		"name": "Alice",
		"id": "1",
		"auId": "%s",
		"email": "alice@mail.ru",
		"dir": "/mail/alice/",
		"isVip": false,
		"isCommunity": false,
		"isVideoChannel": false
	}
</script>"""

    info = extract(page % '42')
    assert info['username'] == 'alice'
    assert info['mail_uid'] == info['au_id'] == '42'

    assert 'mail_uid' not in extract(page % '')


def test_parse_datetime_accepts_float_epoch_timestamps():
    """Reddit's createdUtc (and friends) arrive as floats like 1700000000.0.

    **Check:** float and decimal-string epochs format like their integer
    forms instead of coming back unformatted, fractional seconds included.
    """
    from socid_extractor.utils import parse_datetime

    assert parse_datetime(1700000000.0) == '2023-11-14 22:13:20 UTC'
    assert parse_datetime('1700000000.5') == '2023-11-14 22:13:20.500 UTC'
    assert parse_datetime(1700000000000.0) == '2023-11-14 22:13:20 UTC'
    # The integer and date forms keep their existing formatting.
    assert parse_datetime(1700000000) == '2023-11-14 22:13:20 UTC'
