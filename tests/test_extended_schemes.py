# -*- coding: utf-8 -*-
"""Offline tests for schemes merged in from the extended plugin pack."""
import json
from pathlib import Path

import pytest

from socid_extractor.main import extract, mutate_url


def test_gdbrowser_api_json():
    """GDBrowser API: extract Geometry Dash profile with social crosslinks."""
    body = json.dumps({
        "username": "RobTop",
        "playerID": "71",
        "accountID": "16",
        "rank": 1,
        "stars": 5000,
        "userCoins": 100,
        "youtube": "robtopgames",
        "twitter": "RobTopGames",
        "twitch": "robtopgames",
        "discord": None,
        "instagram": None,
        "tiktok": None,
        "customLink": None,
    })
    info = extract(body)
    assert info.get('username') == 'RobTop'
    assert info.get('uid') == '71'
    assert info.get('gd_account_id') == '16'
    assert info.get('youtube_username') == 'robtopgames'
    assert info.get('twitter_username') == 'RobTopGames'
    assert info.get('twitch_username') == 'robtopgames'
    assert info.get('discord_username') is None
    assert info.get('instagram_username') is None


def test_streamelements_api_json():
    """StreamElements API: extract channel with provider crosslink."""
    body = json.dumps({
        "_id": "5b02f77a398dff6c3fbd887d",
        "username": "teststreamer",
        "displayName": "Test Streamer",
        "avatar": "https://yt3.ggpht.com/avatar.jpg",
        "provider": "youtube",
        "providerId": "UC_j3Wd_7i1mgyoxnU7_yFfg",
        "broadcasterType": "",
        "isPartner": False,
        "suspended": False,
        "inactive": False,
        "profile": {"social": {}},
    })
    info = extract(body)
    assert info.get('uid') == '5b02f77a398dff6c3fbd887d'
    assert info.get('username') == 'teststreamer'
    assert info.get('fullname') == 'Test Streamer'
    assert info.get('provider') == 'youtube'
    assert info.get('provider_id') == 'UC_j3Wd_7i1mgyoxnU7_yFfg'
    assert info.get('is_partner') == 'False'


def test_streamlabs_api_json():
    """Streamlabs API: extract user with primary account crosslink."""
    body = json.dumps({
        "id": 4350278,
        "primary_account": {
            "type": "youtube_account",
            "id": "UCzzotlhxYmISG-HUidWa8VA",
            "username": "TestChannel",
        },
        "partnered": None,
        "logo": "https://yt3.ggpht.com/logo.jpg",
        "token": "abc123",
        "domain": None,
        "ab_test_group": "B",
    })
    info = extract(body)
    assert info.get('uid') == '4350278'
    assert info.get('image') == 'https://yt3.ggpht.com/logo.jpg'
    assert info.get('primary_account_type') == 'youtube_account'
    assert info.get('primary_account_id') == 'UCzzotlhxYmISG-HUidWa8VA'
    assert info.get('primary_account_username') == 'TestChannel'


def test_donatty_api_json():
    """Donatty API: extract user with Twitch crosslink."""
    body = json.dumps({
        "response": {
            "refId": "4a2ff929-d298-4e12-9fe9-b5b462002222",
            "name": "teststreamer",
            "displayName": "Test_Streamer",
            "picture": {"source": "https://static-cdn.jtvnw.net/avatar.png"},
            "registrationDate": "2025-03-12T17:54:26Z",
            "twitch": {"rewards": [], "url": "https://www.twitch.tv/test_streamer"},
            "favicon": {"source": "https://storage.donatty.com/favicon.ico"},
            "status": {"isBlocked": False},
        }
    })
    info = extract(body)
    assert info.get('uid') == '4a2ff929-d298-4e12-9fe9-b5b462002222'
    assert info.get('username') == 'teststreamer'
    assert info.get('fullname') == 'Test_Streamer'
    assert 'jtvnw.net' in info.get('image', '')
    assert info.get('created_at') == '2025-03-12T17:54:26Z'
    assert info.get('twitch_url') == 'https://www.twitch.tv/test_streamer'


def test_visnesscard_api_json():
    """VisnessCard API: extract digital business card with PII."""
    body = json.dumps({
        "active": False,
        "card_id": 6700,
        "end_point": "TESTUSER",
        "first_name": "JOHN",
        "last_name": "SMITH",
        "company_name": "ACME INC",
        "email": "john@example.com",
        "address": "123 Main St",
        "suite": "Apt 4B",
        "city": "Springfield",
        "state": "IL",
        "zip": "62701",
        "business_title": "CEO",
        "company_website_1": "https://acme.example.com",
        "company_website_2": "",
        "views": 42,
        "unique_views": 30,
        "android_icon_key": "https://s3.amazonaws.com/pro-visnesscard/logo.png",
        "icons": [{"image_key": "https://s3.amazonaws.com/pro-visnesscard/icon.png"}],
        "date_created": "2021-04-08T20:24:43.823",
    })
    info = extract(body)
    assert info.get('uid') == '6700'
    assert info.get('username') == 'TESTUSER'
    assert info.get('fullname') == 'JOHN SMITH'
    assert info.get('email') == 'john@example.com'
    assert info.get('company') == 'ACME INC'
    assert info.get('business_title') == 'CEO'
    assert '123 Main St' in info.get('location', '')
    assert 'Apt 4B' in info.get('location', '')
    assert 'Springfield' in info.get('location', '')
    assert info.get('website') == 'https://acme.example.com'
    assert 'icon.png' in info.get('image', '')
    assert info.get('views_count') == '30'
    assert info.get('created_at') == '2021-04-08T20:24:43.823'


def test_vbulletin_v4_profile_identifiers():
    """vBulletin 4 profile pages expose id in RELPATH and username in the header."""
    html = '''
    <meta name="generator" content="vBulletin 4.2.5">
    <script>var RELPATH = "member.php?u=144363";</script>
    <div id="memberinfoheader">
      <a class="avatar" href="member.php?u=144363&amp;s=session">
        <span class="avatarcontainer"><img src="avatar.png"></span>
      </a>
      <div id="userinfo"><span class="member_username">Adam</span></div>
    </div>
    <a class="username" href="member.php?u=60945">visitor</a>
    '''
    info = extract(html)
    assert info.get('uid') == '144363'
    assert info.get('username') == 'Adam'
    assert info.get('image') == 'avatar.png'


def test_vbulletin_v3_profile_identifiers():
    """vBulletin 3 profile pages expose the id in finduser links."""
    html = '''
    <meta name="generator" content="vBulletin 3.8.8">
    <div id="username_box"><h1>Alex <img src="offline.gif"></h1></div>
    <div id="stats"><a href="search.php?do=finduser&amp;u=106">Find posts</a>
      <a href="search.php?do=finduser&amp;u=106&amp;starteronly=1">Find threads</a></div>
    '''
    info = extract(html)
    assert info.get('uid') == '106'
    assert info.get('username') == 'Alex'


def test_vbulletin_thread_with_multiple_participants_has_no_profile_id():
    """A thread with several participant ids must not identify one as the profile."""
    html = '''
    <meta name="generator" content="vBulletin 4.2.5">
    <a href="search.php?do=finduser&amp;u=106">Alex</a>
    <a href="search.php?do=finduser&amp;u=2835">Snejana191</a>
    '''
    info = extract(html)
    assert 'uid' not in info


def test_nodebb_api_json():
    """NodeBB API: extract a saved response without making a request."""
    # Captured 2026-09-13 from the public endpoint in issue #291:
    # https://bbs.aw-ol.com/api/user/username/whycan
    body = (Path(__file__).parent / 'fixtures' / 'nodebb_user.json').read_text(encoding='utf-8')
    info = extract(body)
    assert info.get('_extractor') == 'NodeBB API'
    assert info.get('uid') == '44'
    assert info.get('username') == 'whycan'
    assert info.get('fullname') == 'whycan晕哥'
    assert info.get('image') == '/assets/uploads/profile/44-profileavatar-1680058994111.jpeg'
    assert info.get('created_at') == '2021-05-17 15:16:25.374 UTC'
    assert info.get('latest_activity_at') == '2026-09-07 23:37:21.034 UTC'
    assert info.get('posts_count') == '2104'
    assert info.get('follower_count') == '76'
    assert info.get('following_count') == '0'


def test_nodebb_api_missing_optional_fields():
    body = json.dumps({
        'uid': 7, 'username': 'example', 'userslug': 'example',
        'joindate': None, 'lastonline': 0, 'postcount': 0,
        'icon:bgColor': '#009688', 'email:confirmed': False,
    })
    info = extract(body)
    assert info.get('uid') == '7'
    assert info.get('username') == 'example'
    assert info.get('posts_count') == '0'
    assert 'created_at' not in info
    assert 'latest_activity_at' not in info
    assert 'image' not in info


@pytest.mark.parametrize('body', [
    '{"status":{"code":"not-authorised","message":"Not authorised"}}',
    '{"error":"Forbidden"}',
    '<html><title>401 Unauthorized</title></html>',
    '<html><title>404 Not Found</title></html>',
    '{}',
    # Platform markers in a nested user/list do not identify a profile page.
    '{"users":[{"uid":7,"username":"example","userslug":"example",'
    '"joindate":1621264585374,"postcount":0,"icon:bgColor":"#009688","email:confirmed":false}]}',
    '{"userslug":"example","joindate":1621264585374,"postcount":0,'
    '"icon:bgColor":"#009688","email:confirmed":false}',
    '{"userslug":"example","joindate":1621264585374,"postcount":0,'
    '"icon:bgColor":"#009688","email:confirmed":false,}',
    # Other APIs can have usernames and post counts, without being NodeBB.
    '{"id":7,"username":"example","postcount":12}',
    '{"uid":7,"username":"example","userslug":"example","joindate":1621264585374}',
])
def test_nodebb_api_ignores_errors_and_unrelated_responses(body):
    assert extract(body) == {}


@pytest.mark.parametrize(('profile', 'api'), [
    ('https://forum.example/user/alice', 'https://forum.example/api/user/alice'),
    ('http://forum.example/user/alice/', 'http://forum.example/api/user/alice'),
    ('https://forum.example/community/user/alice-smith', 'https://forum.example/community/api/user/alice-smith'),
    ('https://forum.example/user/alice/posts?sort=newest#top', 'https://forum.example/api/user/alice'),
    ('https://forum.example/user/%E7%94%A8%E6%88%B7?lang=en', 'https://forum.example/api/user/%E7%94%A8%E6%88%B7'),
])
def test_nodebb_profile_url_mutation(profile, api):
    assert (api, set()) in mutate_url(profile)


@pytest.mark.parametrize('url', [
    'https://forum.example/api/user/alice',
    'https://forum.example/api/user/username/alice',
    'https://forum.example/community/api/user/alice',
    'https://forum.example/user/',
])
def test_nodebb_api_url_is_not_mutated_again(url):
    assert not any('/api/api/' in result or '/api/user/' in result for result, _ in mutate_url(url))


# phpBB fixtures are the relevant blocks of real pages, markup intact (tabs as spaces): the
# member list of forums.mozfr.org filtered by name, author searches on
# forum.scssoft.com (phpBB 3.3) and jeepspb.ru (phpBB 3.0), and the profile
# page of forums.mozfr.org. Every phpBB page carries the two flags the scheme
# keys on: the prosilver body id and a link to some member's profile.
PHPBB_BODY = '<body id="phpbb" class="nojs notouch section-memberlist ltr ">'

PHPBB_MEMBER_LIST = PHPBB_BODY + """
<table class="table1 memberlist" id="memberlist">
        <thead>
        <tr>
            <th class="name" data-dfn="Rang, Nom d’utilisateur"><span class="rank-img"><a href="./memberlist.php?username=geckozonefr&amp;mode=&amp;sid=af694c2f2629dd7ee97103fc1e7f3d28&amp;sk=m&amp;sd=d">Rang</a></span><a href="./memberlist.php?username=geckozonefr&amp;mode=&amp;sid=af694c2f2629dd7ee97103fc1e7f3d28&amp;sk=a&amp;sd=a">Nom d’utilisateur</a></th>
            <th class="posts"><a href="./memberlist.php?username=geckozonefr&amp;mode=&amp;sid=af694c2f2629dd7ee97103fc1e7f3d28&amp;sk=d&amp;sd=d#memberlist">Messages</a></th>
            <th class="info"></th>
            <th class="joined"><a href="./memberlist.php?username=geckozonefr&amp;mode=&amp;sid=af694c2f2629dd7ee97103fc1e7f3d28&amp;sk=c&amp;sd=d#memberlist">Inscription</a></th>
                                </tr>
        </thead>
        <tbody>

    <tr class="bg1">
        <td><span class="rank-img">Arias</span><a href="./memberlist.php?mode=viewprofile&amp;u=2&amp;sid=af694c2f2629dd7ee97103fc1e7f3d28" class="username">geckozonefr</a></td>
        <td class="posts"><a href="./search.php?author_id=2&amp;sr=posts&amp;sid=af694c2f2629dd7ee97103fc1e7f3d28" title="Rechercher les messages de l’utilisateur">4</a></td>
        <td class="info">&nbsp;</td>
        <td>10 juin 2003, 14:58</td>
                    </tr>
            </tbody>
    </table>
"""

PHPBB_SEARCH_POST = """<dl class="postprofile">
                        <dt class="author">by <a href="./memberlist.php?mode=viewprofile&amp;u=142&amp;sid=59ee3f2280248ea8f2d475af74b98e18" class="username">John</a></dt>
            <dd class="search-result-date">09 May 2020 10:21</dd>
            <dd>Forum: <a href="./viewforum.php?f=47&amp;sid=59ee3f2280248ea8f2d475af74b98e18">Screenshots</a></dd>
            <dd>Topic: <a href="./viewtopic.php?t=283868&amp;sid=59ee3f2280248ea8f2d475af74b98e18">Sam's Travels</a></dd>
                        <dd>Replies: <strong>12</strong></dd>
            <dd>Views: <strong>1484</strong></dd>
                    </dl>
"""

PHPBB_PROFILE = PHPBB_BODY + """
<h2 class="memberlist-title">Consulte le profil de geckozonefr</h2>
<div class="panel bg1">
    <div class="inner">


    <dl class="left-box details profile-details">
        <dt>Nom d’utilisateur :</dt>
        <dd>
            <span>geckozonefr</span>                                                        </dd>
                                <dt>Rang :</dt> <dd>Arias</dd>                                                        <dt>Groupes :</dt> <dd><select name="g"><option value="18190" selected="selected">Utilisateurs inscrits</option></select> <input type="submit" name="submit" value="Aller" class="button2" /></dd>                                                    </dl>
    </div>
</div>
<div class="panel bg2">
    <div class="inner">
    <dl class="details">
                        <dt>Inscription :</dt> <dd>10 juin 2003, 14:58</dd>
            <dt>Dernière visite :</dt> <dd>07 avr. 2004, 22:23</dd>
                        <dt>Nombre total de messages :</dt>
                <dd>4 | <strong><a href="./search.php?author_id=2&amp;sr=posts&amp;sid=8708b55892d0a9e904900209167bdeef">Rechercher les messages de l’utilisateur</a></strong>                    <br />(0.00 % de tous les messages / 0.00 messages par jour)                                    </dd>
                                </dl>
    </div>
</div>
<a href="./ucp.php?i=pm&amp;mode=compose&amp;u=2&amp;sid=8708b55892d0a9e904900209167bdeef" title="Envoyer un message privé">Envoyer un message privé</a>
<a href="./memberlist.php?mode=viewprofile&amp;u=2&amp;sid=8708b55892d0a9e904900209167bdeef">geckozonefr</a>
"""


def test_phpbb_member_list():
    """phpBB: the member list filtered by name answers with the one row that matches."""
    info = extract(PHPBB_MEMBER_LIST)

    assert info.get('_extractor') == 'phpBB'
    assert info.get('uid') == '2'
    assert info.get('username') == 'geckozonefr'
    assert info.get('posts_count') == '4'
    # the join date comes as the board renders it, in its own language
    assert info.get('created_at') == '10 juin 2003, 14:58'
    assert 'website' not in info

    # a row with a website and a grouped post count, coloured username (vw-bus.ru)
    row = ('<tr class="bg1">\n\t\t<td><span class="rank-img">Партнер Клуба</span>'
           '<a href="./memberlist.php?mode=viewprofile&amp;u=171&amp;sid=0942ed1bf9930b297032bace8805ab4f" '
           'style="color: #66CC00;" class="username-coloured">Alex</a></td>\n'
           '\t\t<td class="posts">1 396</td>\n'
           '\t\t<td class="info"><div><!-- m --><a class="postlink" href="https://www.nemanauto.com/">https://www.nemanauto.com/</a><!-- m --></div></td>\n'
           '\t\t<td>13.10.2006, 13:24:25</td>\n\t\t\t\t\t</tr>')
    info = extract(PHPBB_BODY + '<table class="table1 memberlist" id="memberlist"><tbody>' + row + '</tbody></table>')

    assert info.get('uid') == '171'
    assert info.get('username') == 'Alex'
    assert info.get('posts_count') == '1396'
    assert info.get('created_at') == '13.10.2006, 13:24:25'
    assert info.get('website') == 'https://www.nemanauto.com/'


def test_phpbb_author_search():
    """phpBB: an author search is headed by the same member on every post, and carries nothing else about them."""
    info = extract(PHPBB_BODY + PHPBB_SEARCH_POST + PHPBB_SEARCH_POST.replace('283868', '284658'))

    assert info.get('_extractor') == 'phpBB'
    assert info.get('uid') == '142'
    assert info.get('username') == 'John'
    assert 'posts_count' not in info
    assert 'created_at' not in info

    # phpBB 3.0 writes the header without "by" and without a class on the link
    info = extract(PHPBB_BODY + """<dl class="postprofile">
            <dt class="author"> <a href="./memberlist.php?mode=viewprofile&amp;u=2965&amp;sid=3a6895e9cdd8dc41bbe8501f3c768970">Red</a></dt>
            <dd>23 ноя 2014, 18:31</dd>
            <dd>&nbsp;</dd>

                <dd>Форум: <a href="./viewforum.php?f=3&amp;sid=3a6895e9cdd8dc41bbe8501f3c768970">Разборка - продам, подарю </a></dd>
                <dd>Тема: <a href="./viewtopic.php?f=3&amp;t=8093&amp;sid=3a6895e9cdd8dc41bbe8501f3c768970">комплект резины cooper st 30&quot;x9.5</a></dd>

            <dd>Ответов: <strong>9</strong></dd>
            <dd>Просмотров: <strong>2639</strong></dd>
        </dl>
""")

    assert info.get('uid') == '2965'
    assert info.get('username') == 'Red'

    # a URL-rewriting mod leaves both link forms on one page (4x4.tomsk.ru): the
    # name agrees across posts and the id comes from the posts that still carry it
    rewritten = PHPBB_SEARCH_POST.replace(
        './memberlist.php?mode=viewprofile&amp;u=142&amp;sid=59ee3f2280248ea8f2d475af74b98e18', 'https://forum.example/member142.html')
    info = extract(PHPBB_BODY + rewritten + PHPBB_SEARCH_POST)

    assert info.get('uid') == '142'
    assert info.get('username') == 'John'

    # a post whose author has no profile link names them but gives no id
    guest = PHPBB_SEARCH_POST.replace(
        'by <a href="./memberlist.php?mode=viewprofile&amp;u=142&amp;sid=59ee3f2280248ea8f2d475af74b98e18" class="username">John</a>',
        '<span> John</span>')
    assert extract(PHPBB_BODY + '<a href="./memberlist.php?mode=viewprofile&amp;u=1">Team</a>' + guest) == {}


def test_phpbb_profile_page():
    """phpBB: the profile names its owner first and carries the id in the search link."""
    info = extract(PHPBB_PROFILE)

    assert info.get('_extractor') == 'phpBB'
    assert info.get('uid') == '2'
    assert info.get('username') == 'geckozonefr'
    assert info.get('created_at') == '10 juin 2003, 14:58'
    assert info.get('posts_count') == '4'


def test_phpbb_ignores_pages_about_other_people():
    """A page with several members on it is a listing, not an answer about one of them."""
    # a keyword search lists posts by everyone
    search = PHPBB_BODY + PHPBB_SEARCH_POST + PHPBB_SEARCH_POST.replace('u=142', 'u=20027').replace('John', 'Jan_J')
    assert extract(search) == {}

    # an unfiltered member list is the whole board
    row = PHPBB_MEMBER_LIST[PHPBB_MEMBER_LIST.index('<tr class="bg1">'):PHPBB_MEMBER_LIST.index('</tbody>')]
    listing = PHPBB_MEMBER_LIST.replace(row, row + row.replace('u=2&amp;', 'u=1194&amp;').replace('geckozonefr', 'gecko'))
    assert extract(listing) == {}

    # a name that matches nobody leaves the table without a profile link
    empty = PHPBB_MEMBER_LIST.replace(row, '<tr class="bg1">\n\t\t<td colspan="4">Aucun membre ne correspond à ce critère.</td>\n\t</tr>\n')
    assert extract(empty) == {}

    # the login wall echoes the profile URL back in its redirect, which names nobody
    wall = (PHPBB_BODY + '<h2 class="login-title">The board requires you to be registered and logged in to view profiles.</h2>'
            '<input type="hidden" name="redirect" value="./memberlist.php?mode=viewprofile&amp;u=1743&amp;sid=567f6e931545fafe7608ab2f5c759534" />')
    assert extract(wall) == {}


# Gitea / Forgejo fixtures are the relevant lines of real profile pages, markup intact
# (icons dropped): gitea.com/lunny (Gitea 1.2x layout, window config as JSON) and
# code.uplex.de/Karsten (Forgejo layout, window config as a JS object). Both carry the
# three flags the scheme keys on: the avatar card id, appSubUrl and a followers link.
GITEA_PROFILE = """<meta property="og:title" content="Lunny Xiao">
<meta property="og:type" content="profile">
<meta property="og:image" content="https://gitea.com/avatars/5739143ce171af62d1ff0baa027dacfd5e5ffe9c28b7b92fc4ed02d952ab1cc3">
<meta property="og:url" content="https://gitea.com/lunny">
<script type="application/json" id="global-window-config">{"appSubUrl":"","appUrl":"https://gitea.com/"}</script>
<div role="main" aria-label="Lunny Xiao" class="page-content user profile">
<div id="profile-avatar-card" class="ui fitted segment">
	<div class="flex-divided-list items-px-default muted-links">
		<div class="item flex-relaxed-list">
			<span class="tw-text-center">
				lunny
			</span>
				<span class="tw-text-center">Lunny Xiao</span>
			<div class="tw-text-center">
				<a href="/lunny?tab=followers"><svg class="svg octicon-person"></svg>109 Followers</a> · <a href="/lunny?tab=following">93 Following</a>
			</div>
		</div>
			<div class="item">
				<span class="tw-flex-1">Silicon Valley</span>
			</div>
		<div class="item"><span><svg class="svg octicon-calendar"></svg>Joined on <relative-time weekday="" year="numeric" threshold="P0Y" month="short" day="numeric" prefix="" datetime="2018-11-27T17:33:38Z">2018-11-27</relative-time></span></div>
	</div>
</div>
"""

FORGEJO_PROFILE = r"""<meta property="og:title" content="Simon">
<meta property="og:url" content="https://code.uplex.de/Karsten">
<meta property="og:type" content="profile">
<meta property="og:image" content="https://code.uplex.de/avatars/e42ffee59111f2ed474b3e765b93ac17">
<script>
	window.config = {
		appUrl: 'https:\/\/code.uplex.de\/',
		appSubUrl: '',
	};
</script>
<div role="main" aria-label="Karsten" class="page-content user profile">
<div id="profile-avatar-card" class="ui card">
	<div class="content tw-break-anywhere profile-avatar-name">
		<span class="header text center">Simon</span>
		<span class="username">Karsten </span>
		<div class="tw-mt-2 tw-flex tw-items-center tw-gap-2 tw-justify-center">
			<span>
				<a class="muted" href="/Karsten?tab=followers"><svg class="svg octicon-people"></svg>0 followers</a> · <a class="muted" href="/Karsten?tab=following">0 following</a>
			</span>
		</div>
	</div>
	<div class="extra content tw-break-anywhere">
		<ul>
			<li><svg class="svg octicon-calendar"></svg><span>Joined on <absolute-date weekday="" year="numeric" month="short" day="numeric" date="2025-10-27T21:22:41+01:00">2025-10-27</absolute-date></span></li>
		</ul>
	</div>
</div>
"""


# Gitea 1.21 and older: the profile card of three versions, cut from real pages with
# the people replaced. None has the #profile-avatar-card that 'Gitea / Forgejo' keys on.
GITEA_1_9_PROFILE = """<meta property="og:title" content="mira" />
<meta property="og:type" content="profile" />
<meta property="og:image" content="https://git.example.org/avatars/0c1d2e3f" />
<div class="ui card">
	<div class="content wrap">
		<span class="username text center">mira</span>
	</div>
	<div class="extra content wrap">
		<ul class="text black">
			<li><i class="octicon octicon-clock"></i> Joined on Apr 09, 2021</li>
			<li>
				<i class="octicon octicon-person"></i>
				<a href="/mira/followers">
					12 Followers
				</a>
				-
				<a href="/mira/following">
					3 Following
				</a>
			</li>
		</ul>
	</div>
</div>
"""

GITEA_1_13_PROFILE = """<meta property="og:title" content="mira" />
<meta property="og:type" content="profile" />
<meta property="og:image" content="https://git.example.org/user/avatar/mira/-1" />
<div class="ui card">
	<div class="content wrap">
		<span class="username text center">mira</span>
	</div>
	<div class="extra content wrap">
		<ul class="text black">
			<li><svg viewBox="0 0 16 16" class="svg octicon-clock" width="16" height="16"></svg> Joined on Aug 12, 2024</li>
		</ul>
	</div>
</div>
<a class=' item' href="/mira?tab=following">
	<svg viewBox="0 0 16 16" class="svg octicon-person" width="16" height="16"></svg>  Following
	<div class="ui label">3</div>
</a>
<a class=' item' href="/mira?tab=followers">
	<svg viewBox="0 0 16 16" class="svg octicon-person" width="16" height="16"></svg>  Followers
	<div class="ui label">12</div>
</a>
"""

GITEA_1_21_PROFILE = """<meta property="og:title" content="Mira Okafor">
<meta property="og:type" content="profile">
<meta property="og:image" content="https://git.example.org/avatars/0c1d2e3f">
<div class="content gt-word-break profile-avatar-name">
	<span class="header text center">Mira Okafor</span>
	<span class="username text center">mira</span>
	<div class="gt-mt-3">
		<a class="muted" href="/mira?tab=followers"><svg class="gt-mr-2 svg octicon-person"></svg>12 Followers</a> · <a class="muted" href="/mira?tab=following">3 Following</a>
	</div>
</div>
<div class="extra content gt-word-break">
	<ul>
			<li>
				<svg viewBox="0 0 16 16" class="svg octicon-location" width="16" height="16"></svg>
				<span class="gt-f1">Lagos, Nigeria</span>
			</li>
			<li>
				<svg viewBox="0 0 16 16" class="svg octicon-link" width="16" height="16"></svg>
				<a target="_blank" rel="noopener noreferrer me" href="https://mira.example.org/">https://mira.example.org/</a>
			</li>
		<li><svg viewBox="0 0 16 16" class="svg octicon-calendar" width="16" height="16"></svg> <span>Joined on <relative-time format="datetime" year="numeric" month="short" day="numeric" datetime="2024-08-04T17:44:26Z">2024-08-04</relative-time></span></li>
	</ul>
</div>
"""


def test_gitea_profile_page():
    """Gitea / Forgejo: the Gitea 1.2x profile layout."""
    info = extract(GITEA_PROFILE)

    assert info['_extractor'] == 'Gitea / Forgejo'
    assert info['username'] == 'lunny'
    assert info['fullname'] == 'Lunny Xiao'
    assert info['image'] == 'https://gitea.com/avatars/5739143ce171af62d1ff0baa027dacfd5e5ffe9c28b7b92fc4ed02d952ab1cc3'
    assert info['created_at'] == '2018-11-27T17:33:38Z'
    assert info['follower_count'] == '109'
    assert info['following_count'] == '93'


def test_forgejo_profile_page():
    """Gitea / Forgejo: the Forgejo layout, where the date is an <absolute-date>."""
    info = extract(FORGEJO_PROFILE)

    assert info['_extractor'] == 'Gitea / Forgejo'
    assert info['username'] == 'Karsten'
    assert info['fullname'] == 'Simon'
    assert info['created_at'] == '2025-10-27T21:22:41+01:00'
    assert info['follower_count'] == '0'
    assert info['following_count'] == '0'


def test_gitea_profile_edge_cases():
    """Gitea / Forgejo: no full name, localised and grouped counts, a localhost avatar, no profile."""
    # og:title falls back to the username when the user set no full name
    bare = FORGEJO_PROFILE.replace('content="Simon"', 'content="Karsten"')
    assert 'fullname' not in extract(bare)

    # labels are localised and counts can carry separators: only the number is read
    german = GITEA_PROFILE.replace('109 Followers', '1.234 Abonnenten').replace('93 Following', '5 Folgt')
    info = extract(german)
    assert info['follower_count'] == '1234'
    assert info['following_count'] == '5'

    # an instance that never set ROOT_URL links its avatars to localhost: dropped
    local = GITEA_PROFILE.replace('https://gitea.com/avatars/', 'http://127.0.0.1:3000/avatars/')
    assert 'image' not in extract(local)

    # the same chrome without a followers link (an organisation page) names nobody
    org = GITEA_PROFILE.replace('<a href="/lunny?tab=followers">', '<a href="/lunny?tab=members">')
    assert extract(org) == {}


def test_gitea_legacy_profile_page():
    """Gitea 1.21 and older: three generations of the profile card."""
    info = extract(GITEA_1_9_PROFILE)
    assert info == {
        '_extractor': 'Gitea 1.21 and older',
        'username': 'mira',
        'image': 'https://git.example.org/avatars/0c1d2e3f',
        'created_at': '2021-04-09',
        'follower_count': '12',
        'following_count': '3',
    }

    info = extract(GITEA_1_13_PROFILE)
    assert info['_extractor'] == 'Gitea 1.21 and older'
    assert info['created_at'] == '2024-08-12'
    assert info['follower_count'] == '12'
    assert info['following_count'] == '3'

    info = extract(GITEA_1_21_PROFILE)
    assert info['_extractor'] == 'Gitea 1.21 and older'
    assert info['username'] == 'mira'
    assert info['fullname'] == 'Mira Okafor'
    assert info['created_at'] == '2024-08-04T17:44:26Z'
    assert info['location'] == 'Lagos, Nigeria'
    assert info['website'] == 'https://mira.example.org/'
    assert info['follower_count'] == '12'


def test_gitea_legacy_profile_edge_cases():
    """Gitea 1.21 and older: an RFC 1123 date, a translated date, no profile, the current layout."""
    # 1.19 writes the date attribute as RFC 1123, with the plus sign escaped
    rfc = GITEA_1_21_PROFILE.replace('datetime="2024-08-04T17:44:26Z"', 'datetime="Tue, 03 Jun 2025 14:26:52 &#43;0300"')
    assert extract(rfc)['created_at'] == '2025-06-03T14:26:52+03:00'

    # a translated label with no attribute: the date is left out, the rest stays
    german = GITEA_1_13_PROFILE.replace('Joined on Aug 12, 2024', 'Beigetreten am 12. Aug. 2024')
    info = extract(german)
    assert 'created_at' not in info
    assert info['username'] == 'mira'

    # the same chrome without the username span (a 404, an organisation) names nobody
    assert extract(GITEA_1_13_PROFILE.replace('username text center', 'header text center')) == {}

    # pages with #profile-avatar-card stay with the scheme they had
    assert extract(GITEA_PROFILE)['_extractor'] == 'Gitea / Forgejo'
    assert extract(FORGEJO_PROFILE)['_extractor'] == 'Gitea / Forgejo'


MISSKEY_USER = {
    'id': '9abcdefgh0', 'name': 'Mika Example', 'username': 'mika', 'host': None,
    'avatarUrl': 'https://misskey.example/proxy/avatar.webp?url=x&avatar=1',
    'isBot': False, 'isCat': True, 'isLocked': False, 'isSuspended': False,
    'createdAt': '2023-04-05T06:07:08.090Z', 'updatedAt': '2026-01-02T03:04:05.060Z',
    'bannerUrl': 'https://misskey.example/files/banner', 'description': 'Notes about tea',
    'location': 'Sapporo', 'birthday': '1990-02-03', 'lang': 'ja-JP',
    'fields': [
        {'name': 'Site', 'value': 'https://mika.example'},
        {'name': 'Pronouns', 'value': 'they/them'},
    ],
    'followersCount': 41, 'followingCount': 28, 'notesCount': 1576,
}


def test_misskey_api_json():
    info = extract(json.dumps(MISSKEY_USER))

    assert info == {
        '_extractor': 'Misskey API',
        'uid': '9abcdefgh0',
        'username': 'mika',
        'fullname': 'Mika Example',
        'bio': 'Notes about tea',
        'image': 'https://misskey.example/proxy/avatar.webp?url=x&avatar=1',
        'image_bg': 'https://misskey.example/files/banner',
        'location': 'Sapporo',
        'birthday': '1990-02-03',
        'links': "['https://mika.example']",
        'is_bot': 'False',
        'is_locked': 'False',
        'is_suspended': 'False',
        'follower_count': '41',
        'following_count': '28',
        'posts_count': '1576',
        'created_at': '2023-04-05T06:07:08.090Z',
        'updated_at': '2026-01-02T03:04:05.060Z',
    }


def test_misskey_api_empty_profile_and_errors():
    bare = dict(MISSKEY_USER, name=None, description=None, bannerUrl=None, location=None, birthday=None, fields=[])
    info = extract(json.dumps(bare))
    assert info['username'] == 'mika'
    for field in ('fullname', 'bio', 'image_bg', 'location', 'birthday', 'links'):
        assert field not in info

    # what the endpoint says about a user it does not have
    assert extract('{"error":{"message":"No such user.","code":"NO_SUCH_USER","kind":"client"}}') == {}


PEERTUBE_ACCOUNT = {
    'url': 'https://tube.example/accounts/nell', 'name': 'nell', 'host': 'tube.example',
    'avatars': [
        {'width': 48, 'path': '/lazy-static/avatars/small.jpg', 'fileUrl': 'https://tube.example/lazy-static/avatars/small.jpg'},
        {'width': 600, 'path': '/lazy-static/avatars/big.jpg', 'fileUrl': 'https://tube.example/lazy-static/avatars/big.jpg'},
    ],
    'id': 17, 'hostRedundancyAllowed': False, 'followingCount': 3, 'followersCount': 12,
    'createdAt': '2022-03-04T05:06:07.080Z', 'displayName': 'Nell Example',
    'description': 'Videos about bees', 'updatedAt': '2025-06-07T08:09:10.110Z', 'userId': 9,
}


def test_peertube_api_json():
    info = extract(json.dumps(PEERTUBE_ACCOUNT))

    assert info == {
        '_extractor': 'PeerTube API',
        'uid': '17',
        'username': 'nell',
        'fullname': 'Nell Example',
        'bio': 'Videos about bees',
        'image': 'https://tube.example/lazy-static/avatars/big.jpg',
        'follower_count': '12',
        'following_count': '3',
        'created_at': '2022-03-04T05:06:07.080Z',
        'updated_at': '2025-06-07T08:09:10.110Z',
    }


def test_peertube_api_avatar_shapes_and_errors():
    # before 4.2: one 'avatar' object with a path only
    old = dict(PEERTUBE_ACCOUNT, avatar={'path': '/lazy-static/avatars/old.png'})
    del old['avatars']
    assert extract(json.dumps(old))['image'] == 'https://tube.example/lazy-static/avatars/old.png'

    bare = dict(PEERTUBE_ACCOUNT, avatars=[], description=None)
    info = extract(json.dumps(bare))
    assert info['username'] == 'nell'
    assert 'image' not in info and 'bio' not in info

    # what the endpoint says about an account it does not have
    assert extract('{"type":"about:blank","title":"Not Found","detail":"Account not found","status":404}') == {}


# DataLife Engine: userinfo templates as sites ship them, cut to the profile block with
# the people replaced. dle_root and dle_login_hash come from the inline script the
# engine puts on every page, the canonical link is what marks the page as a profile.
DLE_CHROME = """<script>
var dle_root       = '/';
var dle_login_hash = '0123456789abcdef0123456789abcdef01234567';
</script>
<ul class="login-menu"><li><a href="/index.php?do=register">Регистрация</a></li><li><a href="/index.php?do=lostpassword">Забыли пароль?</a></li></ul>
"""


DLE_USER_PAGE = '<link rel="canonical" href="https://dle.example.org/user/tavi/">\n' + DLE_CHROME


DLE_STOCK_PROFILE = DLE_USER_PAGE + """<div class="userinfo">
<img src="//dle.example.org/uploads/fotos/foto_17.jpg" alt="">
<h1>Пользователь: tavi</h1>
<ul>
<li><span class="grey">Полное имя:</span> <b>Тави Орлов</b></li>
<li><span class="grey">Группа:</span> <span style="color:red">Журналисты</span></li>
<li><span class="grey">Место жительства:</span> Сызрань</li>
<li><span class="grey">Количество публикаций:</span> 1 204 [<a href="/user/tavi/news/">Просмотреть все публикации</a>, <a href="/user/tavi/rss.xml">RSS</a>]</li>
<li><span class="grey">Количество комментариев:</span> 37 [<a href="/index.php?do=lastcomments&amp;userid=17">Последние комментарии</a>]</li>
<li><span class="grey">Дата регистрации:</span> 29 ноября 2021, 19:30</li>
<li><span class="grey">Последнее посещение:</span> Сегодня, 12:10</li>
</ul>
</div>
"""


DLE_BARE_LABELS_PROFILE = DLE_USER_PAGE + """<div class="usp">
<div class="usp__name"><h1>Пользователь tavi</h1></div>
<ul class="usp__list">
<li><div>Имя</div><div>Неизвестно</div></li>
<li><div>Место жительства</div><div>Неизвестно</div></li>
<li><div>Зарегистрирован</div><div>16 февраля 2018 09:49</div></li>
<li><div>Последняя активность</div><div>15 декабря 2026 14:27</div></li>
<li><div>Группа</div><div>Посетители</div></li>
<li><div>Кол-во публикаций</div><div>723 [ <a href="/user/tavi/news/">Просмотреть все публикации</a> ]</div></li>
</ul>
</div>
"""


DLE_ENGLISH_PROFILE = DLE_USER_PAGE + """<table class="userinfo">
<tr><td>User: </td><td><b>tavi</b></td></tr>
<tr><td>Full Name: </td><td></td></tr>
<tr><td>Registration Date: </td><td>26 April 2016 05:49</td></tr>
<tr><td>Last Date: </td><td>3 November 2026 04:08</td></tr>
<tr><td>Group:</td><td>Editors</td></tr>
</table>
"""


# an article: under each comment the template prints its author's registration date
DLE_ARTICLE_WITH_COMMENTS = '<link rel="canonical" href="https://dle.example.org/soft/82-disk-tool.html">\n' + DLE_CHROME + """
<h1>Disk Tool 9.1</h1>
<div class="comment">
<img src="//dle.example.org/uploads/fotos/foto_301.jpg" alt="">
<a href="https://dle.example.org/user/rehan/">rehan</a>
<ul><li>Группа: Посетители</li><li>Зарегистрирован: 14 апреля 2013, 21:28</li></ul>
<div class="text">Спасибо, работает.</div>
</div>
"""


def test_dle_profile_page():
    """DataLife Engine: the stock template, one with bare labels, the English pack."""
    assert extract(DLE_STOCK_PROFILE) == {
        '_extractor': 'DataLife Engine',
        'username': 'tavi',
        'fullname': 'Тави Орлов',
        'image': '//dle.example.org/uploads/fotos/foto_17.jpg',
        'role': 'Журналисты',
        'location': 'Сызрань',
        'created_at': '2021-11-29T19:30',
        'posts_count': '1204',
        'comments_count': '37',
    }

    # labels without a colon and placeholders in the empty fields. Neither the count
    # nor the username is read: no colon after the one, no RSS link for the other
    assert extract(DLE_BARE_LABELS_PROFILE) == {
        '_extractor': 'DataLife Engine',
        'role': 'Посетители',
        'created_at': '2018-02-16T09:49',
        'latest_activity_at': '2026-12-15T14:27',
    }

    assert extract(DLE_ENGLISH_PROFILE) == {
        '_extractor': 'DataLife Engine',
        'username': 'tavi',
        'role': 'Editors',
        'created_at': '2016-04-26T05:49',
        'latest_activity_at': '2026-11-03T04:08',
    }


def test_dle_not_a_profile():
    """DataLife Engine: pages of a DLE site that are not a user page."""
    # an article with comments has the labels and the dates, of the commenters
    assert extract(DLE_ARTICLE_WITH_COMMENTS) == {}
    assert extract(DLE_ARTICLE_WITH_COMMENTS, request_url='https://dle.example.org/soft/82-disk-tool.html') == {}

    # any other page of the site has the same chrome, with its "Регистрация" link
    assert extract(DLE_CHROME + '<h1>Новости</h1><p>Регистрация: открыта до 1 марта</p>') == {}

    # a date without a year ("Сегодня, 12:10") does not make a profile
    assert extract(DLE_ENGLISH_PROFILE.replace('26 April 2016 05:49', 'Today, 05:49')) == {}

    # a template with no canonical link is a profile when it was asked for as one
    bare = DLE_ENGLISH_PROFILE.replace(DLE_USER_PAGE, DLE_CHROME)
    assert extract(bare) == {}
    assert extract(bare, request_url='https://dle.example.org/index.php?subaction=userinfo&user=tavi')['username'] == 'tavi'
    assert extract(bare, request_url='https://dle.example.org/user/tavi/')['username'] == 'tavi'


def test_dle_profile_values_of_someone_else():
    """DataLife Engine: a label word in the menu, a neighbour's avatar, the next label as a value."""
    # "Имя" is also a menu link, with another link after it; the field itself is empty
    menu = '<ul class="menu"><li><a href="/names/">Имя</a></li><li><a href="/emblems/">Эмблемы</a></li></ul>'
    info = extract(DLE_STOCK_PROFILE.replace('<div class="userinfo">', menu + '<div class="userinfo">')
                   .replace('<b>Тави Орлов</b>', ''))
    assert 'fullname' not in info
    assert info['role'] == 'Журналисты'

    # the comments widget shows other people's avatars with a full address, the profile
    # its own with a relative one: that is the one read, and only when the host is known
    widget = '<div class="lastcomments"><img src="//cdn.example.net/uploads/fotos/foto_25761.jpg"> rehan: спасибо</div>'
    relative = (widget + DLE_STOCK_PROFILE + '<p>' + 'Свежие комментарии на сайте. ' * 80 + '</p>' + widget).replace(
        '<img src="//dle.example.org/uploads/fotos/foto_17.jpg" alt="">', '<img src="/uploads/fotos/17.jpg" alt="">')
    assert 'image' not in extract(relative)
    assert extract(relative, request_url='https://dle.example.org/user/tavi/')['image'] == 'https://dle.example.org/uploads/fotos/17.jpg'

    # empty fields in a template without colons: the next label is not a value
    empty = DLE_BARE_LABELS_PROFILE.replace('<div>Неизвестно</div>', '').replace('<div>Посетители</div>', '')
    assert extract(empty) == {
        '_extractor': 'DataLife Engine',
        'created_at': '2018-02-16T09:49',
        'latest_activity_at': '2026-12-15T14:27',
    }

    # nor is the next label of the login form beside the profile
    login = '<form>Имя: <input name="login_name"> Пароль: <input name="login_password" type="password"></form>'
    info = extract(DLE_ENGLISH_PROFILE.replace('<table class="userinfo">', login + '<table class="userinfo">'))
    assert 'fullname' not in info


def test_dle_profile_dates():
    """DataLife Engine: a Ukrainian date."""
    ukrainian = DLE_STOCK_PROFILE.replace('Дата регистрации:</span> 29 ноября 2021, 19:30', 'Реєстрація:</span> 12 квітня 2024 19:37')
    assert extract(ukrainian)['created_at'] == '2024-04-12T19:37'
