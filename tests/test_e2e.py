#!/usr/bin/env python3
import json

import pytest

from socid_extractor.activation import get_twitter_headers
from socid_extractor.main import parse, extract, mutate_url, HEADERS


def test_lemmy_api():
    """Lemmy API"""
    body, status = parse('https://lemmy.nz/api/v3/user?username=Dave', timeout=10)
    assert status == 200
    info = extract(body)
    assert info.get('uid') == '2'
    assert info.get('username') == 'Dave'


def test_misskey_api():
    """Misskey API"""
    import requests
    # the endpoint only answers POST, which parse() does not send
    page = requests.post('https://misskey.io/api/users/show', json={'username': 'syuilo'}, headers=HEADERS, timeout=10)
    assert page.status_code == 200
    info = extract(page.text)

    assert info.get('_extractor') == 'Misskey API'
    assert info.get('username') == 'syuilo'
    assert info.get('created_at', '').startswith('20')
    assert info.get('posts_count', '').isdigit()


@pytest.mark.skip(reason="VK web is SPA; static fetch has no embed with ownerId (2026)")
def test_vk_user_profile_full():
    """VK user profile"""
    info = extract(parse('https://vk.com/idsvyatoslavs')[0])

    assert info.get('vk_id') == '134173165'
    assert info.get('vk_username') == 'idsvyatoslavs'
    assert info.get('fullname') in ('Святослав Степанов', 'Svyatoslav Stepanov')


@pytest.mark.skip(reason="VK web is SPA; static fetch has no embed with ownerId (2026)")
def test_vk_user_profile_no_username():
    """
    VK user profile
    VK user profile foaf page
    """
    info = extract(parse('https://vk.com/id352219887')[0])
    assert info.get('vk_id') == '352219887'
    assert info.get('vk_username') is None
    assert info.get('fullname') in ('Роман Горелышев', 'Roman Gorelyshev')


@pytest.mark.skip(reason="VK web is SPA; static fetch has no embed with ownerId (2026)")
def test_vk_closed_user_profile():
    """VK user profile"""
    info = extract(parse('https://vk.com/alex')[0])
    assert info.get('fullname') in ('Alexander Chudaev | VK', "Александр Чудаев | ВКонтакте")

@pytest.mark.skip(reason="broken")
def test_vk_blocked_user_profile():
    """VK user profile"""
    info = extract(parse('https://vk.com/alexaimephotography')[0])
    assert info.get('fullname') in ('Alex Aimé', 'Alex Aim&#233;', 'Alex Aim&#233; | ВКонтакте', 'Alex Aim&#233; | VK')

@pytest.mark.skip(reason="broken")
def test_yandex_disk():  # Sometimes throws captcha, mostly because of fraudulent IPs
    """Yandex Disk file"""
    info = extract(parse('https://yadi.sk/d/xRJFp3s2QWYv8')[0])
    assert info.get('yandex_uid') == '225171618'
    assert info.get('name') == 'Trapl  Zdenek'


@pytest.mark.rate_limited
def test_yandex_reviews():
    """Yandex Reviews user profile"""
    info = extract(parse('https://reviews.yandex.ru/user/1a7dv00dqrdgjf6qkyn8kw37jw')[0])

    assert info.get('yandex_public_id') == '1a7dv00dqrdgjf6qkyn8kw37jw'
    assert info.get('fullname') == 'Darya Gindina'
    assert info.get(
        'image') == 'https://avatars.mds.yandex.net/get-yapic/59871/oLXpnRHSVknK56vRAYx2Iuya6U-1/islands-200'
    assert info.get('is_verified') == 'False'
    assert info.get('reviews_count') == '0'
    assert info.get('following_count') == '0'
    assert info.get('follower_count') == '0'


@pytest.mark.github_failed
@pytest.mark.rate_limited
def test_instagram():
    """Instagram"""
    # The logged-out profile page preloads the user only for a browser TLS
    # fingerprint; plain requests gets the error shell. maigret fetches
    # Instagram the same way (protection: tls_fingerprint).
    curl_requests = pytest.importorskip('curl_cffi.requests')
    page = curl_requests.get('https://www.instagram.com/zhanna/', impersonate='chrome', timeout=30).text
    if 'instagram://user?username=zhanna' not in page:
        pytest.skip('Instagram answered with a login wall or its error page (rate limited)')
    info = extract(page)

    assert info.get('username') == 'zhanna'
    assert info.get('fullname') == 'Zhanna Shamis'
    assert info.get('id') == '105153'
    assert 'cdninstagram.com' in info.get('image', '')
    assert 'http://twitter.com/zhanna' in info.get('links', '')
    assert info.get('is_private') == 'False'
    assert info.get('is_verified') == 'False'
    assert int(info.get('follower_count')) > 0
    assert int(info.get('post_count')) > 0


@pytest.mark.github_failed
def test_instagram_api():
    headers = {
        'User-Agent': 'Mozilla/5.0 (Linux; Android 9; SM-A102U Build/PPR1.180610.011; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/74.0.3729.136 Mobile Safari/537.36 Instagram 155.0.0.37.107 Android (28/9; 320dpi; 720x1468; samsung; SM-A102U; a10e; exynos7885; en_US; 239490550)',
    }

    info = extract(parse('https://i.instagram.com/api/v1/users/6828488622/info', headers=headers)[0])

    assert info.get('id') == '6828488622'
    assert info.get('username') == 'kusna_nana'
    assert 'image' in info


@pytest.mark.rate_limited  # Cloudflare challenges non-browser clients on every profile page
def test_medium():
    info = extract(parse('https://medium.com/@lys1n', timeout=10)[0])

    assert info.get('medium_id') == '4894fec6b289'
    assert info.get('medium_username') == 'lys1n'
    assert info.get('fullname') == 'Марк Лясин'
    # assert info.get('twitter_username') == 'lys1n'
    assert info.get('is_suspended') == 'False'
    assert 'follower_count' in info
    assert 'following_count' in info


def test_medium_rss():
    """Medium RSS"""
    url, headers = mutate_url('https://medium.com/@lys1n')[0]
    info = extract(parse(url, headers=headers)[0])

    assert info.get('_extractor') == 'Medium RSS'
    assert info.get('username') == 'lys1n'
    assert info.get('fullname') == 'Марк Лясин'
    assert 'medium.com' in info.get('image', '')


def test_odnoklassniki():
    # ok.ru answers in under a second from most places but times out on CI
    # runners with parse()'s 3s default
    info = extract(parse('https://ok.ru/profile/46054003', timeout=10)[0])

    assert info.get('ok_id') == '46054003'

    info = extract(parse('https://ok.ru/andrey.ostashenya')[0])

    assert info.get('ok_user_name_id') == 'andrey.ostashenya'
    assert info.get('ok_id') == '576861363171'


@pytest.mark.github_failed
def test_habr():
    """Habrahabr JSON"""
    info = extract(parse('https://habr.com/ru/users/m1rko/')[0])

    assert info.get("username") == "m1rko"
    assert info.get("about") == "автор, переводчик, редактор"
    assert info.get("gender") == "0"
    assert info.get("rating") == "0"
    assert int(info.get("karma")) >= 1284
    assert info.get("fullname") == "Анатолий Ализар"
    assert info.get("is_readonly") == "False"
    assert info.get(
        "image") == "//habrastorage.org/getpro/habr/avatars/4ec/bd0/85d/4ecbd085d692835a931d03174ff19539.png"
    # the whole scheme went empty when Habr started sending "reach": null, which
    # the regex it used to cut authorRefs out with required to be a string
    assert info.get("created_at") == "2016-12-13T13:34:40+00:00"
    # read out of followStats, which the field used to re-read instead of its count
    assert info.get("following_count") == "6"
    assert int(info.get("posts_count")) >= 689


@pytest.mark.github_failed
def test_habr_no_image():
    """Habrahabr JSON"""
    info = extract(parse('https://habr.com/ru/users/ne555/')[0])

    # assert info.get('uid') == '1800409'  # No more presented within the new site version
    assert info.get('username') == 'ne555'
    assert 'image' not in info
    # habrastorage.org used to be a flag of this scheme, and an author with no
    # avatar is exactly the page that does not carry it
    assert info.get('_extractor') == 'Habrahabr JSON'
    assert info.get('created_at') == '2018-08-07T10:04:01+00:00'


@pytest.mark.skip(reason="down")
def test_twitter_shadowban_no_account():
    info = extract(parse('https://shadowban.eu/.api/sgfrgrrr')[0])

    assert info.get('has_tweets') == 'False'
    assert info.get('is_exists') == 'False'
    assert info.get('username') == 'sgfrgrrr'
    assert 'is_protected' not in info
    assert 'has_ban' not in info
    assert 'has_search_ban' not in info
    assert 'has_banned_in_search_suggestions' not in info


@pytest.mark.skip(reason="down")
def test_twitter_shadowban():
    info = extract(parse('https://shadowban.eu/.api/trump')[0])

    assert info.get('has_tweets') == 'True'
    assert info.get('is_exists') == 'True'
    assert info.get('username') == 'Trump'
    assert info.get('is_protected') == 'False'
    assert info.get('has_ban') == 'False'
    assert info.get('has_search_ban') == 'False'
    assert info.get('has_banned_in_search_suggestions') == 'False'


def test_twitter_api():
    _, headers = get_twitter_headers({})
    info = extract(parse(
        'https://twitter.com/i/api/graphql/ZRnOhhXPwue_JGILb9TNug/UserByScreenName?variables=%7B%22screen_name%22%3A%22cardiakflatline%22%2C%22withHighlightedLabel%22%3Atrue%7D',
        headers=headers)[0])

    assert info.get('uid') == 'VXNlcjo0NTkyNjgxNg=='
    assert info.get('fullname') == 'Cardiak'
    assert info.get(
        'bio') == '#Jersey Multi Platinum Grammy Award Winning Producer for J.Cole, DrDre,KendrickLamar, Eminem,MeekMill,RickRoss,Drake,Wale,Ace Hood,T.I,LloydBanks,Kanye,Fabolous'
    assert info.get('created_at') == '2009-06-09 19:59:57+00:00'
    assert info.get('image') == 'https://pbs.twimg.com/profile_images/745944619213557760/vgapfpjV.jpg'
    assert info.get('image_bg') == 'https://pbs.twimg.com/profile_banners/45926816/1487198278'
    assert info.get('is_protected') == 'False'
    assert info.get('links') == "['http://www.flatlinekits.com']"
    assert info.get('location') == 'Los Angeles, CA'
    assert 'follower_count' in info
    assert 'following_count' in info
    assert 'favourites_count' in info


@pytest.mark.skip(reason="broken")
def test_reddit():  # Broken. Site move onto new version. Finding the right cookie for old version to load might help.
    info = extract(parse('https://www.reddit.com/user/Diascamara/', timeout=10)[0])

    assert info.get('reddit_id') == 't5_a8vxj'
    assert info.get('reddit_username') == 'Diascamara'
    assert info.get('fullname') == 'Diascamara'
    assert info.get('is_employee') == 'False'
    assert info.get('is_nsfw') == 'True'
    assert info.get('is_mod') == 'True'
    assert info.get('is_following') == 'True'
    assert info.get('has_user_profile') == 'True'
    assert info.get('created_at').startswith('2018-01-06')
    assert info.get('hide_from_robots') == 'True'
    assert int(info.get('total_karma')) > int(30000)
    assert int(info.get('post_karma')) > int(7000)


@pytest.mark.skip(reason="requires facebookexternalhit UA; use url_mutations via CLI")
@pytest.mark.github_failed
def test_facebook_user_profile():
    info = extract(parse('https://www.facebook.com/zuck/',
                         headers={'User-Agent': 'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)'})[0])

    assert info.get('uid') == '4'
    assert info.get('username') == 'zuck'
    assert info.get('fullname') == 'Mark Zuckerberg'
    assert 'image' in info
    assert 'all' not in info


@pytest.mark.skip(reason="broken")
def test_facebook_group():
    info = extract(parse('https://www.facebook.com/discordapp/')[0])

    assert info.get('uid') == '858412104226521'
    assert info.get('username') == 'discord'
    assert 'all' not in info


@pytest.mark.skip(reason="broken")
def test_github_api():
    info = extract(parse('https://api.github.com/users/soxoj')[0])

    assert info.get('uid') == '31013580'
    assert info.get('image') == 'https://avatars.githubusercontent.com/u/31013580?v=4'
    assert info.get('created_at') == '2017-08-14T17:03:07Z'
    assert 'follower_count' in info
    assert 'following_count' in info
    assert 'public_gists_count' in info
    assert 'public_repos_count' in info
    assert info.get('bio') == 'Head of OSINT Center of Excellence'
    assert info.get('blog_url') == 'soxoj.com'

@pytest.mark.skip(reason="it works but is skipped for the sake of successful tests")
def test_yandex_disk_photos():  # Occasional captcha
    info = extract(parse('https://yadi.sk/a/oiySK_wg3Vv5p4')[0])
    assert info.get('yandex_uid') == '38569641'
    assert info.get('name') == 'Вербочка'


@pytest.mark.github_failed
def test_my_mail_main():
    info = extract(parse('https://my.mail.ru/mail/zubovo/')[0])

    assert info.get('mail_id') == '13425818'
    # there is no auId on this page
    assert 'mail_uid' not in info
    assert info.get('name') == 'Олег Зубов'
    assert info.get('username') == 'zubovo'
    assert info.get('email') == 'zubovo@mail.ru'
    assert info.get('is_vip') == 'False'
    assert info.get('is_community') == 'False'
    assert info.get('is_video_channel') == 'False'


@pytest.mark.github_failed
def test_my_mail_communities():
    # also video, apps, photo
    info = extract(parse('https://my.mail.ru/mail/zubovo/communities/')[0])

    assert info.get('mail_id') == '13425818'
    assert info.get('mail_uid') == '6667000454247668890'
    assert info.get('au_id') == '6667000454247668890'
    assert info.get('name') == 'Олег Зубов'
    assert info.get('username') == 'zubovo'
    assert info.get('email') == 'zubovo@mail.ru'
    assert info.get('is_vip') == 'False'
    assert info.get('is_community') == 'False'
    assert info.get('is_video_channel') == 'False'


@pytest.mark.skip(reason="captcha")
def test_yandex_music_user_profile():
    """Yandex Music AJAX request"""
    headers = {'referer': 'https://music.yandex.ru/users/pritisk/playlists'}
    info = extract(parse('https://music.yandex.ru/handlers/library.jsx?owner=pritisk', headers=headers)[0])

    assert info.get('yandex_uid') == '16480689'
    assert info.get('username') == 'pritisk'
    assert info.get('name') == 'Юрий Притиск'
    assert info.get(
        'image') == 'https://avatars.mds.yandex.net/get-yapic/29310/gK74BTyv8LrLRT0mQFIR2xcWv8-1/islands-200'
    assert info.get('is_verified') == 'False'
    assert info.get('liked_albums') == '0'
    assert info.get('liked_artists') == '0'
    assert info.get('email') == 'pritisk@yandex.ru'


@pytest.mark.skip(reason="failed from github CI infra IPs")
def test_yandex_zen_user_profile():
    info = extract(parse('https://zen.yandex.ru/user/uyawkukxyf60ud6hjrxr2rq130')[0])

    assert info.get('yandex_public_id') == 'uyawkukxyf60ud6hjrxr2rq130'
    assert info.get('fullname') == 'Нина Кравченко'
    assert info.get(
        'image') == 'https://avatars.mds.yandex.net/get-yapic/51169/DKXVQdtL3tZ5cayBXnnicLaKcE-1/islands-200'
    assert info.get('messenger_guid') == 'e4615300-548b-9a46-73cf-527d47fe57ed'
    assert info.get('links') == '[]'
    assert info.get('type') == 'user'
    assert int(info.get('comments_count')) > 20
    assert info.get('status') == 'active'
    assert 'following_count' in info
    assert 'follower_count' in info


@pytest.mark.skip(reason="down. service no longer exists")
def test_yandex_o_user_profile():  # The page parsed redirects to realty.ya.ru. Service is dead for now.
    """Yandex O"""
    info = extract(parse('https://o.yandex.ru/profile/9q4zmvn5437umdqqyge3tp3vpr/')[0])

    assert info.get('yandex_public_id') == '9q4zmvn5437umdqqyge3tp3vpr'
    assert info.get('fullname') == 'ТВОЙ-СЕЙФ'
    assert info.get(
        'image') == 'https://avatars.mds.yandex.net/get-yapic/64336/enc-0f3ec480eef5850e5ff4e08522ebb6639b998592a4246af4df656b59d2d95fd8/islands-retina-50'
    assert info.get('score') == 'Ten'


@pytest.mark.skip(reason="down")  # yandex.ru/q answers 504, including its own root
def test_yandex_znatoki_user_profile():
    info = extract(parse('https://yandex.ru/q/profile/zftrw5fzczde6841qgmfn7d2ag/')[0])

    assert info.get('yandex_znatoki_id') == '39eec711-5675-56b1-beb5-a1f393d2ee66'
    assert info.get('bio') == 'Создатель проекта Nike Fans'
    assert info.get('name') == 'Александр Яковлев'
    # assert info.get('yandex_uid') == '52839599'  # Deprecated
    assert info.get(
        'image') == 'https://avatars.mds.yandex.net/get-yapic/39249/wpCNlu2qMFmQ3dtshEvhaZH4W7I-1/islands-200'
    assert info.get('is_org') == 'False'
    assert info.get('is_banned') == 'False'
    assert info.get('is_deleted') == 'False'
    assert info.get('created_at') == '2019-04-08T16:23:37.576163+00:00'
    assert 'last_answer_at' in info
    assert 'rating' in info
    assert info.get('gender') == 'm'
    assert info.get('links') == "['https://nikefans.ru']"
    assert info.get('verified_categories') == "['спорт']"
    # assert info.get('is_from_q') == 'False'  # Deprecated
    # assert info.get('is_bad_or_shock') == 'False'
    assert info.get('is_excluded_from_rating') == 'False'
    assert info.get(
        'teaser') == 'Люблю Nike, спорт и активный образ жизни. С 2012 года я изучаю все, что связано с брендом Nike, веду блог.'
    # assert info.get('facebook_username') == 'nikefansru' #  Not presented
    # assert info.get('instagram_username') == 'nike.fans.russia'  #  Not presented
    assert info.get('telegram_username') == 'nikefansru'
    assert info.get('vk_username') == 'nikejoy'


@pytest.mark.skip(reason="non-actual, yandex updated bugbounty pages")
def test_yandex_bugbounty():
    info = extract(parse('https://yandex.ru/bugbounty/researchers/canyoutestit/')[0])

    assert info.get('yandex_uid') == '690526182'
    assert info.get('firstname') == 'Артем'
    assert info.get('username') == 'canyoutestit'
    assert info.get('email') == 'artebel@mail.ru'
    assert info.get('url') == 'https://facebook.com/artembelch'

    info = extract(parse('https://yandex.ru/bugbounty/researchers/bdanyok/')[0])
    assert info.get('yandex_uid') == '65212420'
    assert info.get('firstname') == 'Данил'
    assert info.get('username') == 'bdanyok'
    assert info.get('email') == 'bdanyok@yandex.ru'

    info = extract(parse('https://yandex.ru/bugbounty/researchers/t-a-neo/')[0])
    assert info.get('yandex_uid') == '584521278'
    assert info.get('firstname') == 'taneo'
    assert info.get('username') == 't-a-neo'


@pytest.mark.skip(reason="broken")
def test_behance():
    info = extract(parse('https://www.behance.net/patrickseymour', 'gpv=behance.net:profile:appreciated; ilo0=true')[0])

    assert info.get('uid') == '376641'
    assert info.get('fullname') == 'Patrick Seymour'
    assert info.get('last_name') == 'Seymour'
    assert info.get('first_name') == 'Patrick'
    assert info.get('username') == 'patrickseymour'
    assert info.get('is_verified') == 'True'
    assert info.get('bio') == 'False'
    assert info.get('image').startswith('https://mir-s3-cdn-cf.behance.net/user/')
    assert info.get('city') == 'Montreal'
    assert info.get('country') == 'Canada'
    assert info.get('location') == 'Montreal, Quebec, Canada'
    assert info.get('created_at').startswith('2011-03-23')
    assert info.get('occupation') == 'Art director • Illustrator '
    assert info.get(
        'links') == "['http://twitter.com/PatrickSeymour', 'http://facebook.com/patrickseymourillustrateur', 'http://linkedin.com/in/patrick-seymour-70334b2b?trk=hp-identity-photo', 'http://vimeo.com/user9401948', 'http://pinterest.com/patrickseymour', 'http://instagram.com/patrickseymour']"
    assert info.get('twitter_username') == 'PatrickSeymour'
    assert 'comments' in info
    assert 'followers_count' in info
    assert 'following_count' in info
    assert 'profile_views' in info
    assert 'project_views' in info
    assert 'appreciations' in info


def test_500px():
    """500px GraphQL API"""
    mutated_url = mutate_url('https://500px.com/p/iansobolev')
    url, add_headers = mutated_url[0]
    info = extract(parse(url, headers=add_headers)[0])

    assert info.get('uid') == 'HRA5PXRDuG'
    assert info.get('username') == 'iansobolev'
    assert info.get('fullname') == 'Ian Sobolev'
    assert info.get('city') == 'Toronto'
    assert info.get('country') == 'Canada'
    assert info.get('image').startswith('https://cdn-static-prod-com.500px.cloud/user-avatar/')
    assert int(info.get('follower_count')) > 0


def test_google_documents():  # Does work on the second try
    """Google Document API"""
    URL = 'https://docs.google.com/spreadsheets/d/1HtZKMLRXNsZ0HjtBmo0Gi03nUPiJIA4CC4jTYbCAnXw/edit#gid=0'
    info = extract(parse(URL)[0])

    assert info.get('org_name') == 'Gooten'
    assert info.get('mime_type') == 'application/vnd.google-apps.ritz'

    mutated_url = mutate_url(URL)

    assert len(mutated_url) == 1
    url, add_headers = mutated_url[0]

    info = extract(parse(url, headers=add_headers)[0])

    assert info.get("created_at") == "2016-02-16T18:51:52.021Z"
    assert info.get("updated_at") == "2019-10-23T17:15:47.157Z"
    assert info.get("fake_gaia_id") == "08262007110170219638"
    assert info.get("fullname") == "andy"
    assert info.get("email") == "andy@gooten.com"
    # assert info.get("image") == "https://lh3.googleusercontent.com/a-/AOh14GheZe1CyNa3NeJInWAl70qkip4oJ7qLsD8vDy6X=s64"
    assert info.get("email_username") == "andy"


@pytest.mark.skip(reason="Bitbucket UI/embed changed; test user URL 404 (2026)")
def test_bitbucket():
    info = extract(parse('https://bitbucket.org/arny/')[0])

    assert info.get('uid') == '57ad342a-ec8f-42cb-af05-98175b72b8db'
    assert info.get('fullname') == 'arny'
    assert info.get('nickname') == 'arny'
    assert info.get('created_at') == '2009-11-23T10:41:04.355755+00:00'
    assert info.get('image') == 'https://bitbucket.org/account/arny/avatar/'
    assert info.get('is_service') == 'False'
    assert info.get('is_active') == 'True'


@pytest.mark.skip(reason="cloudflare")
def test_steam():
    info = extract(parse('https://steamcommunity.com/id/GabrielSantosMariano/')[0])

    assert info.get('uid') == '76561198315585536'
    assert info.get('username') == 'GabrielSantosMariano'
    assert info.get('nickname') == 'Gabriel! Santos, Mariano.'


@pytest.mark.skip(reason="cloudflare")
def test_steam_hidden():
    info = extract(parse('https://steamcommunity.com/id/Elvoc/')[0])

    assert info.get('uid') == '76561197976127725'
    assert info.get('username') == 'Elvoc'
    assert info.get('nickname') == 'Elvoc'


@pytest.mark.requires_cookies
def test_yandex_realty_offer_cookies():  # Occasional captcha
    cookies = open('yandex.test.cookies').read()
    info = extract(parse('https://realty.yandex.ru/offer/6693796897016240731/', cookies)[0])
    assert info.get('yandex_uid') == '1260401477'
    assert info.get('name') == 'Яндекс Аренда'


@pytest.mark.requires_cookies
def test_gitlab_cookies():
    URL = 'https://gitlab.com/markglenfletcher'
    cookies = open('gitlab.test.cookies').read()

    info = extract(parse(URL, cookies)[0])

    mutated_url = mutate_url(URL)
    assert len(mutated_url) == 1
    url, add_headers = mutated_url[0]

    info = extract(parse(url, headers=add_headers)[0])

    assert info.get('uid') == '419655'
    assert info.get('fullname') == 'Mark Fletcher'
    assert info.get('username') == 'markglenfletcher'
    assert info.get('state') == 'active'
    assert info.get('image') == 'https://gitlab.com/uploads/-/system/user/avatar/419655/avatar.png'


def test_gitlab_api():
    """Gitlab API"""
    # an instance that is not gitlab.com: the scheme used to be pinned to that host
    url, _ = mutate_url('https://gitlab.eclipse.org/gallasko')[0]
    info = extract(parse(url, timeout=15)[0])

    assert info.get('_extractor') == 'Gitlab API'
    assert info.get('uid') == '19437'
    assert info.get('username') == 'gallasko'
    assert info.get('fullname') == 'Gallas Gaye'
    assert info.get('state') == 'active'
    assert info.get('website') == 'https://gitlab.eclipse.org/gallasko'


def test_flarum_api():
    """Flarum API"""
    # /u/<name> is Discourse's route too, so the link yields several mutations and
    # only the Flarum one answers with a user object
    url = next(u for u, _ in mutate_url('https://discuss.flarum.org/u/luceos') if '/api/users?' in u)
    # filter[q] is a search, so the answer is a list and the transform has to pick
    # the exact match out of it -- hence the request URL being passed in
    info = extract(parse(url, timeout=15)[0], request_url=url)

    assert info.get('_extractor') == 'Flarum API'
    assert info.get('uid') == '1376'
    assert info.get('username') == 'luceos'
    assert info.get('created_at') == '2015-08-27T08:12:58+00:00'
    assert info.get('image', '').startswith('https://discuss.flarum.org/assets/avatars/')


def test_mastodon_api():
    """Mastodon API"""
    # mastodon.social was never in the list of 23 hosts this scheme used to carry
    url, _ = mutate_url('https://mastodon.social/@Gargron')[0]
    info = extract(parse(url, timeout=15)[0])

    assert info.get('_extractor') == 'Mastodon API'
    assert info.get('uid') == '1'
    assert info.get('username') == 'Gargron'
    assert info.get('fullname') == 'Eugen Rochko'
    assert info.get('created_at').startswith('2016-03-16')
    # counts and last-seen move every day, so only their presence is asserted
    assert int(info.get('posts_count')) > 0


@pytest.mark.skip(reason='Failed in GitHub CI')
def test_blogger():
    info = extract(parse('https://b0ltay.blogspot.ru')[0])

    assert info.get('uid') == '10725121405978587846'
    assert info.get('blog_id') == '9057808199412143402'


@pytest.mark.github_failed
def test_d3():
    """D3.ru"""
    info = extract(parse('https://d3.ru/user/nomad62')[0])

    assert info.get('uid') == '126836'


@pytest.mark.skip(reason="broken")
def test_stack_exchange():
    info = extract(parse('https://stackoverflow.com/users/198633/inspectorg4dget')[0])

    assert info.get('uid') == '198633'
    assert info.get('stack_exchange_uid') == '67986'
    assert info.get('gravatar_url') == 'https://gravatar.com/5b9c04999233026354268c2ee4237e04'
    assert info.get('gravatar_username') == 'inspectorg4dget'
    assert info.get('gravatar_email_md5_hash') == '5b9c04999233026354268c2ee4237e04'


@pytest.mark.skip(reason="SoundCloud returns 403 / empty embed for automated clients (2026)")
def test_soundcloud():
    """SoundCloud"""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/89.0.4389.82 Safari/537.36'}
    info = extract(parse('https://soundcloud.com/danielpatterson', headers=headers)[0])

    assert info.get('uid') == '78365'
    assert info.get('username') == 'danielpatterson'
    assert info.get('name') == 'Daniel Patterson'
    assert info.get('following_count') == '23'
    assert info.get('follower_count') == '36'
    assert info.get('is_verified') == 'False'
    assert info.get('image') == 'https://i1.sndcdn.com/avatars-000222811304-x9f1ao-large.jpg'
    assert info.get('location') == 'Baton Rouge'
    assert info.get('country_code') == 'US'
    assert info.get('created_at') is None
    assert info.get('updated_at') == '2018-08-23T17:22:43Z'
    assert info.get('comments_count') == '0'
    assert info.get('likes_count') == '17'


@pytest.mark.skip(reason="broken")
def test_vcru():
    info = extract(parse('https://vc.ru/u/6587-pavel-stolyarov')[0])

    assert info.get('uid') == '6587'
    assert info.get('username') == '6587-pavel'
    assert info.get('name') == 'Павел'


@pytest.mark.github_failed
def test_livejournal():
    info = extract(parse('https://julia-klay.livejournal.com/')[0])

    assert info.get('uid') == '83505610'
    assert info.get('name') == 'julia_klay'
    assert info.get('username') == 'julia_klay'
    assert info.get('is_personal') == 'True'
    assert info.get('is_community') == 'False'


@pytest.mark.skip(reason="doesnt work without proxy, 503 error")
def test_myspace():
    info = extract(parse('https://myspace.com/katelynryry')[0])

    assert info.get('uid') == '8158005'
    assert info.get('username') == 'katelynryry'


@pytest.mark.skip(reason="youtube remove google+ links from channel pages")
def test_youtube():
    info = extract(parse('https://www.youtube.com/channel/UCbeOQiPo5SjX8Q_IoSooBig')[0])

    assert info.get('gaia_id') == '117503292148966883754'
    assert info.get('name') == 'Art NI'


@pytest.mark.skip(reason="broken")
def test_google_maps():
    info = extract(parse('https://www.google.com/maps/contrib/117503292148966883754')[0])

    # assert info.get('contribution_level').startswith('Level 3 Local Guide')
    assert info.get('name') == 'Art NI'
    assert int(info.get('contributions_count')) >= 73

@pytest.mark.skip(reason="it works but is skipped for the sake of successful tests")
def test_deviantart():
    info = extract(parse('https://www.deviantart.com/muse1908')[0])

    assert info.get('country') == 'France'
    # assert info.get('gender') == 'female' #  No longer specified within the test page
    assert info.get('website') == 'www.purelymuse.com'
    assert info.get('username') == 'MuseMercier'
    assert info.get(
        'links') == "['https://www.instagram.com/muse.mercier/', 'https://twitter.com/musenews']"
    assert info.get('tagline') == 'Nothing worth having is easy...'
    assert info.get('bio').startswith('Hi! My name is Muse Mercier,') is True
    assert info.get('created_at').startswith('2005-06-16')


@pytest.mark.github_failed
def test_tumblr():
    info = extract(parse('https://alexaimephotography.tumblr.com/')[0])

    assert info.get('fullname') == 'Alex Aimé Photography'
    assert info.get(
        'title') == 'My name is Alex Aimé, and i am a freelance photographer. Originally from Burgundy in France .I am a man of 29 years. Follow me on : www.facebook.com/AlexAimePhotography/'
    assert info.get(
        'links') == "['https://www.facebook.com/AlexAimePhotography/', 'https://500px.com/alexaimephotography', 'https://www.instagram.com/alexaimephotography/', 'https://www.flickr.com/photos/photoambiance/']"
    assert 'image' in info
    assert 'image_bg' in info


@pytest.mark.skip(reason="EyeEm returns 403 for automated clients (2026)")
def test_eyeem():
    info = extract(parse('https://www.eyeem.com/u/blue')[0])

    assert info.get('eyeem_id') == '38760'
    assert info.get('eyeem_username') == 'blue'
    assert info.get('fullname') == 'Blue Lee'
    assert info.get('bio') == 'hello!^_^'
    assert info.get('follower_count') == '8'
    assert info.get('friends_count') == '0'
    assert info.get('liked_photos') == '0'
    assert info.get('photos') == '3'
    assert info.get('facebook_uid') == '1610716256'

@pytest.mark.github_failed
def test_vimeo_html_e2e():
    """Vimeo HTML"""
    info = extract(parse('https://vimeo.com/staff')[0])

    assert info.get('uid') == '152184'
    assert info.get('username') == 'staff'
    assert info.get('fullname') == 'Vimeo'
    assert 'innovative video experience platform' in info.get('bio', '')
    assert 'i.vimeocdn.com/portrait/' in info.get('image', '')
    assert info.get('created_at') == '2007-01-18T16:40:11Z'
    assert info.get('updated_at')
    assert int(info.get('follower_count', 0)) >= 30000
    assert int(info.get('videos_count', 0)) >= 2000
    # All 6 social crosslinks
    assert info.get('twitter_url') == 'https://twitter.com/vimeo'
    assert info.get('instagram_url') == 'https://www.instagram.com/vimeo/'
    assert info.get('facebook_url') == 'https://www.facebook.com/Vimeo/'
    assert info.get('youtube_url') == 'https://www.youtube.com/@vimeo/'
    assert info.get('linkedin_url') == 'https://www.linkedin.com/company/vimeo/'
    assert info.get('tiktok_url') == 'https://www.tiktok.com/@vimeo?lang=en'
    # Combined `links` field excludes self vimeo.com URL
    assert 'vimeo.com/staff' not in info.get('links', '')
    assert 'twitter.com/vimeo' in info.get('links', '')


@pytest.mark.skip(reason="broken")
def test_gravatar():
    info = extract(parse('https://en.gravatar.com/kostbebix.json')[0])

    # assert info.get('gravatar_id') == '17467145'  # Doesn't exist within the page anymore
    assert info.get('username') == 'kostbebix'
    assert info.get('fullname') == 'kost BebiX'
    assert info.get('location') in ('Kyiv, Ukraine', 'Kiev, Ukraine')
    assert info.get('emails') == "['k-bx@k-bx.com']"
    assert info.get('image') == 'https://2.gravatar.com/avatar/d6ac4c55425d6f9d28db9068dbb49e09'
    #  assert info.get('links') == "['http://twitter.com/kost_bebix']" # Doesn't exist within the page anymore
    assert 'emails_username' not in info


def test_pinterest_account():
    """Pinterest profile/board page"""
    info = extract(parse('https://www.pinterest.com/melgaspar666/')[0])

    assert info.get('uid') == '225109818782805421'
    assert info.get('username') == 'melgaspar666'
    assert info.get('fullname') == 'Mel Gaspar'
    assert 'follower_count' in info
    assert 'following_count' in info
    assert 'created_at' in info


def test_pinterest_boards_page():
    """Pinterest profile/board page, /boards/ URL variant"""
    info = extract(parse('https://www.pinterest.com/pinterest/boards/')[0])

    assert info.get('uid') == '424605208526455283'
    assert info.get('username') == 'pinterest'
    assert info.get('fullname') == 'Pinterest'
    assert info.get('bio') == 'Find your reason to go offline. 📌'
    assert info.get('is_partner') == 'True'
    assert int(info.get('board_count')) > 0
    assert int(info.get('follower_count')) > 100


@pytest.mark.skip(reason="service no longer public")
def test_yandex_collections_api():  # Presumably dead. See https://yandex.ru/dev/collections/
    info = extract(parse('http://yandex.uz/collections/api/users/gebial')[0])

    assert info.get('yandex_public_id') == '20vpvmmwpnwyb0dpbnjvy3k14c'
    assert info.get('fullname') == 'yellow_lolo'
    assert info.get(
        'image') == 'https://avatars.mds.yandex.net/get-yapic/62162/enc-325ec489adfdc84e00cb76315a5e214dc95d51408754cd21321958be4b59647a/islands-200'
    assert info.get('gender') == 'm'
    assert info.get('likes') is None
    assert info.get('cards') == '0'
    assert info.get('boards') == '0'
    assert info.get('is_passport') == 'True'
    assert info.get('is_restricted') == 'False'
    assert info.get('is_forbid') == 'False'
    assert info.get('is_km') == 'False'
    assert info.get('is_business') == 'False'


@pytest.mark.skip(reason="failed from github CI infra IPs")
def test_yandex_market():
    info = extract(parse('https://market.yandex.ru/user/z16yy5a9ae7uh030t5bgpkgyqg/reviews')[0])

    assert info.get('username') == 'katerina.jaryschckina'
    assert info.get('yandex_uid') == '207757917'
    assert info.get('yandex_public_id') == 'z16yy5a9ae7uh030t5bgpkgyqg'
    assert info.get('fullname') == 'Екатерина Ярышкинa'
    assert info.get(
        'image') == 'https://avatars.mds.yandex.net/get-yapic/15298/enc-b44c03912bc49d1ba01345b8a2a4facbf24874f4dc922b4eb50b455107676f1a/islands-200'
    assert info.get('reviews_count') == '2'
    assert info.get('is_deleted') == 'False'
    assert info.get('is_hidden_name') == 'True'
    assert info.get('is_verified') == 'False'
    assert info.get(
        'linked_social') == "[{'type': 'vkontakte', 'uid': '137002953', 'username': None, 'profile_id': 12075972}]"
    assert info.get('links') == "['https://vk.com/id137002953']"


@pytest.mark.github_failed
def test_tiktok():
    headers = {
        'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/87.0.4280.141 Safari/537.36'}
    info = extract(parse('https://www.tiktok.com/@red', headers=headers)[0])

    assert info.get('tiktok_id') == '6667977707978850310'
    assert info.get('tiktok_username') == 'red'
    assert info.get('fullname') == '(RED)'
    assert 'bio' in info
    assert 'tiktokcdn' in info.get('image')
    assert info.get('is_verified') == 'True'
    assert info.get('is_secret') == 'False'
    assert info.get('sec_uid') == 'MS4wLjABAAAAVAp3JR-xHP7UnaDt4S9T9eyPqRDwgGiBRnzdZRm63jIGWy5s39a027nKJlu_UjOZ'
    assert int(info.get('following_count')) > 300
    assert int(info.get('follower_count')) > 36000
    assert int(info.get('heart_count')) > 275900
    assert int(info.get('video_count')) > 50
    assert info.get('digg_count') == '0'


@pytest.mark.github_failed
def test_tiktok_hydration_e2e():
    """
    TikTok
    TikTok (legacy SIGI_STATE)
    """
    info = extract(parse('https://www.tiktok.com/@tiktok', timeout=20)[0])

    assert info.get('tiktok_username') == 'tiktok'
    assert len(str(info.get('tiktok_id', ''))) > 5
    assert str(info.get('sec_uid', '')).startswith('MS4wLjAB')
    assert 'tiktokcdn' in (info.get('image') or '')
    assert info.get('is_verified') in ('True', 'False')
    assert 'follower_count' in info
    assert 'fullname' in info


@pytest.mark.github_failed
def test_picsart_api_e2e():
    """
    Picsart API
    """
    URL = 'https://www.picsart.com/u/adam'
    mutated = mutate_url(URL)
    assert len(mutated) >= 1
    url, add_headers = mutated[0]

    info = extract(parse(url, headers=add_headers, timeout=15)[0])

    assert info.get('picsart_username') == 'adam'
    assert info.get('fullname') is not None
    assert info.get('picsart_id') is not None
    assert info.get('is_verified') in ('True', 'False')
    assert 'follower_count' in info


def test_imgur_api_e2e():
    """
    Imgur API
    """
    url = 'https://api.imgur.com/account/v1/accounts/imgur?client_id=546c25a59c58ad7'
    info = extract(parse(url, timeout=15)[0])

    assert info.get('imgur_username') == 'imgur'
    assert info.get('imgur_profile_avatar_url') == 'https://imgur.com/user/imgur/avatar'
    assert info.get('reputation_name') == 'Glorious'
    assert float(info.get('reputation_count', 0)) > 1000


@pytest.mark.skip(reason="failed from github CI infra IPs")
def test_flickr():
    info = extract(parse('https://www.flickr.com/photos/alexaimephotography2020/')[0])

    assert info.get('flickr_id') == '187482857@N04'
    assert info.get('flickr_username') == 'alexaimephotography2020'
    assert info.get('flickr_nickname') == 'aaphotography2020'
    assert info.get('fullname') == 'alexaim%E9 photography'
    assert info.get(
        'image') == 'https://farm66.staticflickr.com/65535/buddyicons/187482857@N04_r.jpg?1584445364#187482857@N04'
    assert int(info.get('photos_count')) > 140
    assert int(info.get('follower_count')) > 180
    assert int(info.get('following_count')) > 70
    assert info.get('created_at').startswith('2020-03-17')
    assert info.get('is_pro') == 'False'
    assert info.get('is_deleted') == 'False'


def test_telegram():
    info = extract(parse('https://t.me/buzovacoin')[0])

    assert info.get('fullname') == 'Buzovacoin'
    assert info.get('bio').startswith('ICO Ольги Бузовой - Платформа BUZAR')
    assert 'image' in info


@pytest.mark.skip(reason="broken")
def test_mssg_me():
    info = extract(parse('https://mssg.me/mr.adam')[0])

    assert info.get('fullname') == 'Mr.Adam'
    assert info.get('bio') == 'Бизнесмен'
    assert info.get('messengers') == "['whatsapp', 'messenger']"
    assert info.get('messenger_values') == "['+77026924715', 'adamcigelnik']"


@pytest.mark.rate_limited  # Cloudflare challenges datacenter IPs; needs a residential proxy
def test_patreon():
    info = extract(parse('https://www.patreon.com/annetlovart')[0])

    assert info.get('patreon_id') == '33913189'
    assert info.get('patreon_username') == 'annetlovart'
    assert info.get('fullname') == 'Annet Lovart'
    assert info.get(
        'links') == "['https://www.facebook.com/322598031832479', 'https://www.instagram.com/annet_lovart', 'https://twitter.com/annet_lovart', 'https://youtube.com/channel/UClDg4ntlOW_1j73zqSJxHHQ']"
    assert info.get('is_nsfw') == 'False'
    assert 'image' in info
    assert 'image_bg' in info
    assert info.get('created_at') == '2020-04-19T16:29:11.000+00:00'
    assert 'bio' in info


@pytest.mark.rate_limited  # Cloudflare challenges datacenter IPs; needs a residential proxy
def test_patreon_rsc():
    """Patreon RSC"""
    # App Router profile: no __NEXT_DATA__, payload comes from the RSC stream.
    info = extract(parse('https://www.patreon.com/kurzgesagt')[0])

    assert info.get('patreon_id') == '43579'
    assert info.get('patreon_username') == 'Kurzgesagt'
    assert info.get('is_nsfw') == 'False'
    assert info.get('created_at') == '2013-08-30T16:09:54.000+00:00'
    assert 'https://www.instagram.com/kurzgesagt' in info.get('links', '')
    # a "$38"-style RSC reference must be resolved to the real summary
    assert info.get('bio', '').startswith('<p ')


@pytest.mark.github_failed
def test_last_fm():
    info = extract(parse('https://www.last.fm/user/alex')[0])

    assert info.get('fullname') == 'Alex'
    assert info.get('bio') == '• scrobbling since 21 Feb 2003'
    assert info.get('created_at') == '2003'
    assert info.get('image') == 'https://lastfm.freetls.fastly.net/i/u/avatar170s/15e455555655c8503ed9ba6fce71d2d6.png'


@pytest.mark.skip(reason="broken")
def test_ask_fm():
    info = extract(parse('https://ask.fm/sasha')[0])

    assert info.get('username') == 'sasha'
    assert info.get('fullname') == 'Александр Чубаров'
    assert info.get('posts_count') == '18'
    assert info.get('likes_count') == '1.06 K'
    assert info.get('location') == 'Красноярск'
    assert 'image' in info


@pytest.mark.github_failed
def test_launchpad():
    info = extract(parse('https://launchpad.net/~antony')[0])

    assert info.get('fullname') == 'Genelyk'
    assert info.get('username') == 'antony'
    assert info.get('languages') == 'Spanish'
    assert info.get('karma') == '0'
    assert info.get('created_at') == '2007-05-17'
    assert info.get('timezone') == 'America/Lima (UTC-0500)'
    assert info.get('openpgp_key') == '62FCE94A1E7871FBFE81F10AB9579C368DD41DF8'


@pytest.mark.skip(reason="broken")
def test_twitch():
    info = extract(parse('https://m.twitch.tv/johnwolfe/profile')[0])

    assert info.get('id') == '36536868'
    assert info.get('username') == 'johnwolfe'
    assert info.get('bio') == 'Horror games. Dead By Daylight. Charity streams. '
    assert info.get('fullname') == 'JohnWolfe'
    assert info.get(
        'image') == 'https://static-cdn.jtvnw.net/jtv_user_pictures/johnwolfe-profile_image-61f8e374d34a8bbd-150x150.png'
    assert info.get(
        'image_bg') == 'https://static-cdn.jtvnw.net/jtv_user_pictures/9d88705b5a305a7e-profile_banner-480.jpeg'
    # assert 'views_count' in info
    assert 'likes_count' in info


@pytest.mark.skip(reason="broken")
def test_linktree():
    info = extract(parse('https://linktr.ee/annetlovart')[0])

    assert info.get('id') == '5420275'
    assert info.get('username') == 'annetlovart'
    assert info.get('image') == 'https://ugc.production.linktr.ee/MidfykWeQemDO5YVdRDv_35849b5fb49c69271d284ade7ffef659'
    assert info.get('is_active') == 'True'
    assert info.get('is_verified') == 'True'
    assert info.get('is_email_verified') == 'True'
    # assert info.get('tier') == 'free' # No longer present withing the page
    assert info.get(
        'links') == "['https://www.etsy.com/people/kwhbrxmb?ref=hdr_user_menu-profile', 'https://www.patreon.com/annetlovart', 'https://uk.wikipedia.org/wiki/Annet_Lovart', 'https://www.facebook.com/annetlovart', 'https://www.behance.net/gallery/96717659/Maya-flowers', 'https://youtu.be/mWU_Lyb9kw4', 'https://instagram.com/annet_lovart', 'https://creativemarket.com/annet_lovart/4945530-Trendy-Floral-Pattern', 'https://www.pinterest.com/annet_lovart/one-stroke-tutorial-annet_lovart/']"


@pytest.mark.skip(reason="broken")
def test_xakep():
    info = extract(parse('https://xakep.ru/author/dmbaturin/')[0])

    assert info.get('fullname') == 'Даниил Батурин'
    assert info.get('image') == 'https://secure.gravatar.com/avatar/b1859c813547de1bba3c65bc4b1a217c?s=150&d=retro&r=g'
    assert info.get(
        'bio') == 'Координатор проекта VyOS (https://vyos.io), «языковед», функциональщик,  иногда сетевой администратор'
    assert info.get('links') == "['https://www.baturin.org']"
    assert info.get('created_at') == '2018'
    assert info.get('gravatar_url') == 'https://gravatar.com/b1859c813547de1bba3c65bc4b1a217c'
    assert info.get('gravatar_username') == 'https://gravatar.com/b1859c813547de1bba3c65bc4b1a217c'
    assert info.get('gravatar_email_md5_hash') == 'b1859c813547de1bba3c65bc4b1a217c'


@pytest.mark.skip(reason="no more author pages for now")
def test_tproger_ru():
    info = extract(parse('https://tproger.ru/author/NickPrice/')[0])

    assert info.get('fullname') == 'Никита Прияцелюк'
    assert info.get('image').startswith('https://secure.gravatar.com/avatar/b6c7803b43433349ff84b11093562594') is True


@pytest.mark.skip(reason="broken")
def test_jsfiddle():
    info = extract(parse('https://jsfiddle.net/user/john')[0])

    assert info.get('fullname') == 'John Michel'
    assert info.get('company') == 'Philadelphia, PA'
    assert info.get('links') == "['https://twitter.com/jhnmchl', 'https://github.com/johnmichel']"
    assert info.get('image') == 'https://www.gravatar.com/avatar/eca9f115bdefbbdf0c0381a58bcaf601?s=80'
    assert info.get('gravatar_url') == 'https://gravatar.com/eca9f115bdefbbdf0c0381a58bcaf601'
    assert info.get('gravatar_username') == 'https://gravatar.com/eca9f115bdefbbdf0c0381a58bcaf601'
    assert info.get('gravatar_email_md5_hash') == 'eca9f115bdefbbdf0c0381a58bcaf601'


def test_disqus_api():
    info = extract(parse(
        'https://disqus.com/api/3.0/users/details?user=username%3Amargaret&attach=userFlaggedUser&api_key=E8Uh5l5fHZ6gD8U3KycjAIAk46f68Zw7C6eW8WSjZvCLXebZ7p0r1yrYDrLilk2F')[
                       0])

    assert info.get('id') == '1593'
    assert info.get('fullname') == 'margaret'
    assert float(info.get('reputation')) > 1
    assert info.get('reputation_label') == 'Average'
    assert info.get('following_count') == '0'
    assert info.get('follower_count') == '0'
    assert info.get('is_power_contributor') == 'False'
    assert info.get('is_anonymous') == 'False'
    assert info.get('created_at') == '2007-11-06T01:14:28'
    assert info.get('upvotes_count') == '0'
    assert info.get('forums_count') == '0'
    assert info.get('image') == 'https://disqus.com/api/users/avatars/margaret.jpg'
    assert info.get("forums_following_count") == "0"
    assert info.get("is_private") == "False"
    assert info.get("comments_count") == "0"


@pytest.mark.github_failed
def test_ucoz_1():
    info = extract(parse('https://av.3dn.ru/index/8-0-Maikl_401')[0])

    assert info.get('fullname') == 'Михаил ко'
    assert info.get('gender') == 'Мужчина'
    assert info.get('created_at') == 'Пятница, 23.01.2015, 15:02'
    assert info.get('latest_activity_at') == 'Пятница, 23.01.2015, 15:07'
    # uid.me deep link no longer present in static HTML (2026)
    assert info.get('location') == 'Российская Федерация'
    assert info.get('city') == 'Москва'
    assert info.get('state') == 'Москва'
    assert info.get('birthday') == '16 Декабря 1971'


@pytest.mark.skip(reason="thaicat.ru often unreachable / connect timeout from CI and local (2026)")
def test_ucoz_2():
    info = extract(parse('http://www.thaicat.ru/index/8-0-koshka')[0])

    assert info.get('fullname') == 'natalya Myunster'
    assert info.get('url') == 'http://www.thaicat.ru/index/8-10419'
    assert info.get('image') == 'http://www.thaicat.ru/avatar/00/20/419858.jpg'
    assert info.get('gender') == 'Женщина'
    assert info.get('created_at') == 'Суббота, 14.01.2012, 17:41'
    assert info.get('latest_activity_at') == 'Суббота, 14.01.2012, 17:41'
    assert info.get('country') == 'Италия'
    assert info.get('city') == 'l\'aquila'
    assert info.get('birthday') == '10 Июля 1975'


def test_ucoz_3():
    info = extract(parse('http://prenatal-club.ucoz.com/index/8-0-koshka')[0])

    assert info.get('url') == 'https://prenatal-club.ucoz.com/index/8-128'
    assert info.get('image') == 'https://425523249.uid.me/avatar.jpg'
    assert info.get('created_at') == 'Среда, 10.03.2010, 09:42'
    assert info.get('latest_activity_at') == 'Среда, 10.03.2010, 09:42'
    # uid.me deep link no longer present in static HTML (2026)
    assert info.get('location') == 'Российская Федерация'
    assert info.get('city') == 'Санкт-Петербург'
    assert info.get('state') == 'Санкт-Петербург'


@pytest.mark.skip(reason="broken")
def test_uidme():
    info = extract(parse('http://uid.me/koshka', timeout=10)[0])

    assert info.get('username') == 'koshka'
    assert info.get('image') == 'https://uid.me/img/avatar/w/z/n/medium_m38dkp68.jpg'
    assert info.get('headline') == '..Но в глубине души моей тоска по крови, ночи, дикости горит (Гессе).'
    assert info.get(
        'bio') == 'Студентка ВНУ, факультет философии (4й курс). Ищу, жду, иду, пишу... Не слишком отличаюсь от большинства людей моего возраста.'
    assert info.get('contacts') == "['dariya-koshka@mail.ru']"
    assert info.get('email') == 'dariya-koshka@mail.ru'
    assert info.get('phone') == '380669243144'
    assert info.get('skype') == 'Dariya Koshka'
    assert info.get('location') == 'Луганск'
    assert info.get('links') == "['http://www.proza.ru/avtor/dahakot']"


@pytest.mark.skip(reason='down')
def test_tapd():  # Broken. Site not responding.
    info = extract(parse('https://tapd.co/api/user/getPublicProfile/betsyalvarezz')[0])

    assert info.get('fullname') == 'Betsy Alvarez'
    assert info.get('username') == 'betsyalvarezz'
    assert int(info.get('views_count')) > 43124
    assert info.get('image') == 'https://distro.tapd.co/x3fwD79IdB0LqOqf.jpeg'
    assert info.get(
        'links') == "['https://www.twitter.com/Betsyalvarezz', 'https://www.instagram.com/Betsyalvarezz', 'https://cash.app/$Betsyalvarezz', 'https://www.tiktok.com/@Betsyalvarezz', 'https://www.instagram.com/Brb.thelabel', 'https://www.youtube.com/c/BetsyAlvarezz', 'https://www.amazon.com/hz/wishlist/ls/2GNHXWNBBCIP0?ref_=wl_share', 'https://onlyfans.com/Betsyalvarezz']"


@pytest.mark.github_failed
def test_buzzfeed():
    info = extract(parse('https://www.buzzfeed.com/lisa')[0])

    assert info.get('uuid') == '408a7d54-6af9-452e-8614-7f44216ed983'
    assert info.get('id') == '43876'
    assert info.get('fullname') == 'lisa'
    assert info.get('username') == 'lisa'
    assert info.get(
        'bio') == 'If I&#39;m not me than who am I? And if I&#39;m somebody else, than why do I look like me?'
    assert info.get('posts_count') == '0'
    assert info.get('created_at').startswith('2009-12-17')
    assert info.get('is_community_user') == 'True'
    assert info.get('is_deleted') == 'False'
    assert info.get(
        'image') == 'https://img.buzzfeed.com/buzzfeed-static/static/user_images/web02/2009/12/17/20/lisa-31169-1261100831-63_large.jpg'


@pytest.mark.github_failed
def test_freelancer():
    info = extract(parse('https://www.freelancer.com/api/users/0.1/users?usernames%5B%5D=theDesignerz&compact=true')[0])

    assert info.get('uid') == '6751536'
    assert info.get('username') == 'theDesignerz'
    assert info.get('fullname') == 'theDesignerz'
    assert info.get('company') == 'theDesignerz'
    assert info.get('country') == 'Pakistan'
    assert info.get('city') == 'Islamabad'
    assert info.get('created_at') == '1355079433'


@pytest.mark.skip(reason="broken")
def test_yelp_username():  # Site uses generated class names, BS captures might not work in near future
    """Yelp"""
    info = extract(parse('http://dima.yelp.com')[0])

    assert info.get('yelp_userid') == 'b_a5icXGK-AXVYZKehgKLw'
    assert info.get('fullname') == 'Dima M.'
    assert info.get('location') == 'Brooklyn, NY'
    assert info.get('image') == 'https://s3-media0.fl.yelpcdn.com/photo/bGiNMDL6FZAtPpMfljRGtg/ls.jpg'


@pytest.mark.skip(reason="broken")
def test_yelp_userid():  # Duplicate?
    """Yelp"""
    info = extract(parse('https://www.yelp.com/user_details?userid=b_a5icXGK-AXVYZKehgKLw')[0])

    assert info.get('yelp_userid') == 'b_a5icXGK-AXVYZKehgKLw'
    assert info.get('fullname') == 'Dima M.'
    assert info.get('location') == 'Brooklyn, NY'
    assert info.get('image') == 'https://s3-media0.fl.yelpcdn.com/photo/bGiNMDL6FZAtPpMfljRGtg/ls.jpg'


def test_trello():
    """Trello API"""
    info = extract(parse('https://trello.com/1/Members/xFubuki')[0])

    assert info.get("id") == "5e78cae55d711a6382e239c1"
    assert info.get("username") == "xfubuki"
    assert info.get("fullname") == "xFubuki"
    assert info.get("type") == "normal"
    assert info.get("is_verified") == "True"
    assert 'image' in info


@pytest.mark.github_failed
@pytest.mark.requires_cookies
@pytest.mark.skip(reason="needs rework")
def test_weibo():  # Broken. Parser not handling redirect
    headers = {
        "cookie": "SUB=_2AkMSeduUf8NxqwFRmfoVzWrmao9wzQzEieKkJSpPJRMxHRl-yT9yqmYJtRB6Ofn1e89SjWihZwr-gsarV1BP4jfFgysA",
        "cache-control": "no-cache"}
    info = extract(parse('https://weibo.com/clairekuo?is_all=1', headers=headers, timeout=10)[0])

    assert info.get("weibo_id") == "1733299783"
    assert info.get("fullname") == "郭靜Claire"


@pytest.mark.github_failed
def test_weibo_api():
    """Weibo API"""
    URL = 'https://weibo.com/clairekuo'
    mutated = mutate_url(URL)
    assert len(mutated) >= 1
    url, add_headers = mutated[0]

    info = extract(parse(url, headers=add_headers, timeout=10)[0])

    assert info.get('weibo_id') == '1733299783'
    assert info.get('username') == 'clairekuo'
    assert info.get('fullname') == '郭靜Claire'
    assert info.get('gender') == 'f'
    assert 'follower_count' in info
    assert 'following_count' in info


@pytest.mark.github_failed
def test_weibo_api_by_id():
    """Weibo API"""
    URL = 'https://weibo.com/u/6215884155'
    mutated = mutate_url(URL)
    assert len(mutated) >= 1
    url, add_headers = mutated[0]

    info = extract(parse(url, headers=add_headers, timeout=10)[0])

    assert info.get('weibo_id') == '6215884155'
    assert 'fullname' in info
    assert 'follower_count' in info


@pytest.mark.skip(reason="broken forever")
def test_icq():
    info = extract(parse('https://icq.im/CaZaNoVa163')[0])

    assert info.get("fullname") == "Cazanova Haxor"
    assert info.get("username") == "CaZaNoVa163"
    assert info.get("image") == "https://ub.icq.net/api/v26/files/avatar/get/?targetNick=CaZaNoVa163&size=1024"


def test_pastebin():
    info = extract(parse('https://pastebin.com/u/GCCXGeneral')[0])

    assert info.get("image") == "https://pastebin.com/cache/img/1/2/20/726408.jpg"
    # Contact email may be omitted on the public profile HTML
    assert info.get("location").startswith("Eastern United States")
    assert 'views_count' in info
    assert 'all_views_count' in info
    assert info.get("created_at") == "Monday 24th of June 2013 12:25:12 AM CDT"


@pytest.mark.skip(reason="broken")
def test_tinder():
    info = extract(parse('https://tinder.com/@john')[0])

    assert info.get("tinder_username") == "john"
    assert info.get("birth_date").startswith("2001")
    assert info.get("id") == "60a46f968cb03901004f78da"
    assert info.get("fullname") == "Wilsonjs"
    assert eval(info.get("education"))[0] == "Universidad de Investigacion Experimental Yachay-Tech"
    assert info.get(
        "image") == "https://images-ssl.gotinder.com/60a46f968cb03901004f78da/original_a9c10ce8-390b-456f-afce-7612941d6f93.jpeg"

    images_list = eval(info.get("images"))
    assert 'https://images-ssl.gotinder.com/60a46f968cb03901004f78da/original_d95eabb0-41a2-4858-b969-c9c8a725e625.jpeg' in images_list


def test_ifunny_co():
    info = extract(parse('https://ifunny.co/user/CuddleKinnz')[0])

    assert info.get("id") == "5ab1fd49a2cf59ac948b456e"
    assert info.get("username") == "CuddleKinnz"
    assert info.get("bio") == "Humor Some Like, Some Hate"
    assert info.get("image", "").startswith("https://")
    assert "/noop/user_photos/" in info.get("image", "")
    # assert int(info.get("follower_count")) >= 0
    # assert int(info.get("following_count")) >= 70
    # assert int(info.get("posts_count")) >= 127
    # assert int(info.get("created_count")) >= 127
    # assert info.get("featured_count") == "7"
    # assert int(info.get("smile_count")) > 32000
    # assert int(info.get("achievement_count")) >= 1
    assert info.get("is_verified") == "False"


@pytest.mark.skip(reason="Wattpad API endpoint is unavailable / unstable from CI (2026)")
def test_wattpad_api():
    # https://wattpad.com/user/JeniferBalanzar
    info = extract(parse('https://www.wattpad.com/api/v3/users/JeniferBalanzar')[0])

    assert info.get("username") == "JeniferBalanzar"
    assert info.get("fullname") == "Jenifer Balanzar"
    assert info.get("image") == "https://img.wattpad.com/useravatar/JeniferBalanzar.128.615375.jpg"
    assert info.get("image_bg") == "https://img.wattpad.com/userbg/JeniferBalanzar.36464.jpg"
    assert info.get("gender") == "Female"
    assert info.get("locale") == "es_MX"
    assert int(info.get("follower_count")) >= 266
    assert int(info.get("following_count")) >= 89
    assert info.get("created_at") == "2019-12-10T00:25:02Z"
    assert info.get("updated_at") == "2020-09-08T08:24:38Z"
    assert info.get("is_verified") == "False"
    assert info.get("verified_email") == "True"


@pytest.mark.skip(reason="broken")
def test_kik():
    info = extract(parse('https://ws2.kik.com/user/mksyx')[0])

    assert info.get("fullname") == "experience true satisfaction"
    assert info.get("image") == "http://profilepics.cf.kik.com/QUwticPE8XU7qm7qrTXbWgCfSu4/orig.jpg"


def test_docker_hub_api():
    # https://hub.docker.com/u/adastra2ankudinov
    info = extract(parse('https://hub.docker.com/v2/users/adastra2ankudinov/')[0])

    assert info.get("uid") == "b4f92258ad95428ea88ba498a883b40a"
    assert info.get("username") == "adastra2ankudinov"
    assert info.get("type") == "User"
    assert info.get("image") is None


def test_mixcloud_api():
    # https://www.mixcloud.com/savath69/
    info = extract(parse('https://api.mixcloud.com/savath69/')[0])

    assert info.get("username") == "savath69"
    assert info.get("country") == "France"
    assert info.get("city") == "Lyon"
    assert info.get("created_at") == "2017-08-06T11:41:02Z"
    assert info.get("updated_at") == "2017-08-06T11:41:02Z"
    assert info.get(
        "image") == "https://thumbnailer.mixcloud.com/unsafe/640x640/profile/d/1/c/a/0f1c-60ec-4f2c-9b04-5a9536c96d51"
    assert int(info.get("follower_count")) >= 25
    assert int(info.get("following_count")) >= 6
    assert int(info.get("cloudcast_count")) >= 5
    assert int(info.get("favorite_count")) >= 0
    assert int(info.get("listen_count")) >= 15
    assert info.get("is_pro") == "False"
    assert info.get("is_premium") == "False"


@pytest.mark.skip(reason="down")
def test_binarysearch_api():  # Broken. Site is not responding.
    info = extract(parse('https://binarysearch.com/api/users/LarryNY/profile')[0])

    assert int(info.get("uid")) >= 10435
    assert info.get("username") == "LarryNY"
    assert info.get("image") == "https://binarysearch.s3-us-west-2.amazonaws.com/LarryNY?hash=1599781403401"
    assert info.get("location") == "New York, NY, USA"
    assert info.get("bio") == "This is fun."
    assert info.get("links") == "https://www.youtube.com/c/Algorithmist/"
    assert info.get("is_admin") == "False"
    assert info.get("is_verified") == "True"
    assert info.get("HistoryPublic") == "False"
    assert info.get("RoomPublic") == "True"
    assert info.get("InviteOnly") == "False"


def test_pr0gramm_api():
    # https://pr0gramm.com/user/TheBorderCrash
    info = extract(parse('https://pr0gramm.com/api/profile/info?name=TheBorderCrash')[0])

    assert int(info.get("uid")) >= 323469
    assert info.get("username") == "TheBorderCrash"
    assert int(info.get("uploadCount")) >= 5859
    assert int(info.get("commentCount")) >= 2497
    assert int(info.get("tagCount")) >= 22900
    assert info.get("likesArePublic") == "False"


@pytest.mark.skip(reason="VK foaf.php returns empty body for unauthenticated clients (2026)")
def test_vk_foaf():
    """VK user profile foaf page"""
    info = extract(parse('https://vk.com/foaf.php?id=1')[0])

    assert info.get("is_private") == "True"
    assert info.get("state") == "verified"
    assert info.get("first_name") in ("Павел", "Pavel")
    assert info.get("last_name") in ("Дуров", "Durov")
    assert info.get("fullname") in ("Павел Дуров", "Pavel Durov")
    assert info.get("gender") == "male"
    assert info.get("created_at") == "2006-09-23 20:27:12+03:00"
    assert info.get("updated_at") == "2018-01-30 01:51:19+03:00"
    assert info.get("website") == "http://t.me/durov"


@pytest.mark.skip(reason="broken")
def test_aparat_api():
    info = extract(parse('https://www.aparat.com/api/fa/v1/user/user/information/username/BoHBiG')[0])

    assert info.get("uid") == "3935310"
    assert info.get("username") == "BoHBiG"
    assert info.get("fullname") == "عمو بیگ"
    assert info.get("image") == "https://static.cdn.asset.aparat.cloud/profile-photo/3935310-182645-b.jpg"
    assert 'follower_count' in info
    assert 'following_count' in info
    assert info.get("is_banned") == "False"
    assert info.get("links") == ("['https://rubika.ir/AmooBiG', 'http://www.telegram.me/amobig', "
                                 "'http://www.instagram.com/amobigstream']")
    assert 'video_count' in info
    assert info.get("bio") == "اینستاگرام:\r\nhttp://www.instagram.com/amobigstream"


def test_memory_lol():
    info = extract(parse('https://api.memory.lol/v1/tw/libsoftiktok')[0])

    assert info.get("id") == "1326229737551912960"
    assert info.get(
        "known_usernames") == "['shaya69830552', 'shaya_ray', 'chayaraichik', 'chayathepatriot', 'cuomomustgo', 'houseplantpotus', 'libsoftiktok']"


def test_duolingo_api():
    info = extract(parse('https://www.duolingo.com/2017-06-30/users?username=maflow')[0])

    assert info.get('uid') == '20353718'
    assert info.get('username') == 'Maflow'
    assert info.get('fullname') == 'Mafer'
    assert info.get('image') == 'https://simg-ssl.duolingo.com/avatar/default_2'
    assert info.get('created_at') == '2014-01-01 19:07:14 UTC'
    assert info.get('url') == 'https://www.duolingo.com/profile/Maflow'
    assert info.get('streak') == '0'
    assert info.get('totalXp') == '411'
    assert info.get('learningLanguage') == 'en'
    assert info.get('fromLanguage') == 'es'
    assert 'bio' not in info


def test_chess_com_api_e2e():
    """Chess.com API"""
    # Cloudflare challenges a browser User-Agent sent by a non-browser client;
    # the scheme's request_headers make parse() send BOT_USER_AGENT instead
    info = extract(parse('https://api.chess.com/pub/player/john')[0])

    assert info.get('chess_user_id') == '95037716'
    assert info.get('username') == 'john'
    assert info.get('fullname') == 'John'
    assert info.get('follower_count').isdigit()
    assert info.get('status') == 'basic'
    assert info.get('country_code') == 'US'
    assert 'chesscomfiles.com' in info.get('image', '')
    assert info.get('is_streamer') == 'False'
    assert info.get('is_verified') == 'False'


@pytest.mark.skip(reason="chess.com HTML endpoint times out from CI (2026)")
def test_chess_com_html_e2e():
    """Chess.com HTML"""
    info = extract(parse('https://www.chess.com/member/john')[0])

    assert info.get('username') == 'John'
    assert info.get('fullname') == 'John'
    assert 'chess.com' in info.get('image', '')


def test_roblox_api_e2e():
    """Roblox user API"""
    info = extract(parse('https://users.roblox.com/v1/users/2191')[0])

    assert info.get('roblox_user_id') == '2191'
    assert info.get('username') == 'john'
    assert info.get('fullname') == 'john'
    assert info.get('is_banned') == 'False'
    assert info.get('is_verified') == 'False'
    assert info.get('created_at') == '2006-08-24T08:42:25.047Z'


def test_roblox_html_e2e():
    """Roblox HTML"""
    info = extract(parse('https://www.roblox.com/users/2191/profile')[0])

    assert info.get('username') == 'john'
    assert info.get('uid') == '2191'
    assert 'rbxcdn.com' in info.get('image', '')


@pytest.mark.rate_limited
def test_stack_exchange_api_e2e():
    """Stack Exchange API"""
    info = extract(parse('https://api.stackexchange.com/2.3/users?order=desc&sort=name&inname=soxoj&site=stackoverflow')[0])

    assert info.get('username') == 'Soxoj1'
    assert info.get('uid') == '15880884'
    assert info.get('account_id') == '21543594'
    assert info.get('reputation') == '1'
    assert 'gravatar.com' in info.get('image', '')
    assert info.get('link') == 'https://stackoverflow.com/users/15880884/soxoj1'
    assert info.get('created_at') == '1620592473'


def test_leetcode_graphql_e2e():
    """LeetCode GraphQL"""
    graphql_url = 'https://leetcode.com/graphql?query=query%20userPublicProfile%28%24username%3A%20String%21%29%20%7B%20matchedUser%28username%3A%20%24username%29%20%7B%20username%20profile%20%7B%20realName%20aboutMe%20userAvatar%20countryName%20company%20school%20ranking%20%7D%20%7D%20%7D&variables=%7B%22username%22%3A%20%22votrubac%22%7D'

    info = extract(parse(graphql_url)[0])

    assert info.get('username') == 'votrubac'
    assert info.get('fullname') == 'Vlad'
    assert info.get('company') == 'Google'
    assert info.get('ranking', '').isdigit()
    assert int(info['ranking']) > 0
    assert 'assets.leetcode.com' in info.get('image', '')


@pytest.mark.github_failed
def test_boosty_api_e2e():
    """Boosty API"""
    info = extract(parse('https://api.boosty.to/v1/blog/soxoj')[0])

    assert info.get('uid') == '10276482'
    assert info.get('fullname') == 'OSINT mindset'
    assert 'boosty.to' in info.get('image', '')
    assert 'митапы' in info.get('blog_title', '')
    assert info.get('telegram_username') == 'soxoj'


def test_warpcast_api_e2e():
    """Warpcast API"""
    info = extract(parse('https://client.warpcast.com/v2/user-by-username?username=dwr.eth')[0])

    assert info.get('uid') == '3'
    assert info.get('username') == 'dwr'
    assert info.get('fullname') == 'Dan Romero'
    assert info.get('bio')
    assert info.get('follower_count')
    assert info.get('twitter_username') == 'dwr'


def test_paragraph_api_e2e():
    """Paragraph API"""
    info = extract(parse('https://paragraph.com/api/blogs/@vitalik')[0])

    assert info.get('uid') == 'aLOC85RCnjhDinsLDfUr'
    assert info.get('fullname') == 'vitalik.eth'
    assert info.get('username') == 'vitalik'
    assert info.get('twitter_username') == 'VitalikButerin'
    assert info.get('wallet_address') == '0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045'


@pytest.mark.skip(reason="broken")
def test_fragment_e2e():  # Broken. The page is a bid list now, not one owner.
    """Fragment"""
    info = extract(parse('https://fragment.com/username/durov')[0])

    assert info.get('telegram_username') == 'durov'
    assert info.get('ton_wallet')
    assert 'tonviewer.com' not in info.get('ton_wallet', '')
    assert info.get('purchased_at')


@pytest.mark.rate_limited
def test_tonometerbot_e2e():
    """Tonometerbot"""
    info = extract(parse('https://tonometerbot.com/@/jaga1985')[0])

    assert info.get('username') == 'jaga1985'
    assert info.get('subscriber_count')
    assert info.get('nft_count')


@pytest.mark.github_failed
def test_spatial_e2e():
    """Spatial"""
    info = extract(parse('https://www.spatial.io/@rammy')[0])

    assert info.get('uid') == '5eceef2dfa7f113e938acf63'
    assert info.get('username') == 'rammy'
    assert info.get('fullname') == 'Rammy'
    assert info.get('bio')
    assert info.get('follower_count')


def test_buymeacoffee():
    """BuyMeACoffee API"""
    # the profile page is behind a Cloudflare challenge; the mutation goes to the app API
    url, headers = mutate_url('https://buymeacoffee.com/johndoe')[0]
    info = extract(parse(url, headers=headers)[0])

    assert info.get('_extractor') == 'BuyMeACoffee API'
    assert info.get('uid') == '15104'
    assert info.get('username') == 'johndoe'
    assert info.get('fullname') == 'John Doe'
    assert info.get('bio', '').startswith('Designer & Art Director, Growing brands.')
    assert 'cdn.buymeacoffee.com' in info.get('image')
    assert info.get('country_code') == 'GB'
    assert info.get('created_at') == '2023-09-13T10:06:12.000000Z'


@pytest.mark.github_failed
@pytest.mark.rate_limited
def test_instagram_graphql_e2e():
    """Instagram GraphQL"""
    headers = {
        'x-ig-app-id': '936619743392459',
        'referer': 'https://www.instagram.com/',
    }
    body, status_code = parse('https://www.instagram.com/api/v1/users/web_profile_info/?username=cristiano', headers=headers)

    # Gracefully skip if rate limited / blocked in current environment
    if status_code in (403, 429) or not body:
        pytest.skip(f"Rate limited or blocked by Instagram API (status {status_code})")

    info = extract(body)

    assert info.get('username') == 'cristiano'
    assert info.get('fullname') == 'Cristiano Ronaldo'
    assert info.get('id') == '173560420'
    assert 'cdninstagram.com' in info.get('image', '')
    assert info.get('is_business') == 'False'
    assert info.get('is_private') == 'False'
    assert info.get('is_verified') == 'True'
    assert int(info.get('follower_count', 0)) > 500000000


def test_instagram_graphql_bio_links_and_tagged_usernames():
    """Instagram GraphQL"""
    body = json.dumps({
        'data': {
            'user': {
                'username': 'ronaldinho',
                'full_name': 'Ronaldinho Gaúcho',
                'biography': 'Instagram oficial de Ronaldinho Gaúcho.\n@tropadobruxo_',
                'bio_links': [{'url': 'https://r10score.net/ronaldinho'}],
                'biography_with_entities': {
                    'entities': [
                        {'user': {'username': 'tropadobruxo_'}},
                        {'hashtag': 'melhor'},
                    ]
                },
                'edge_followed_by': {'count': 80107703},
                'edge_follow': {'count': 600},
                'edge_owner_to_timeline_media': {'count': 3200},
                'is_verified': True,
                'is_private': False,
                'profile_pic_url_hd': 'https://example.com/pic.jpg',
            }
        }
    })

    info = extract(body)

    assert info.get('username') == 'ronaldinho'
    assert info.get('fullname') == 'Ronaldinho Gaúcho'
    assert 'tropadobruxo_' in info.get('bio')
    assert info.get('links') == "['https://r10score.net/ronaldinho']"
    assert info.get('usernames') == "['tropadobruxo_']"
    assert info.get('post_count') == '3200'
    assert info.get('follower_count') == '80107703'
    assert info.get('following_count') == '600'


def test_snapchat():
    """Snapchat"""
    # a browser User-Agent from a non-browser client gets a bare 403; the
    # scheme's request_headers make parse() send BOT_USER_AGENT instead
    info = extract(parse('https://www.snapchat.com/@teamsnapchat')[0])

    # Only the ld+json fields are asserted. Snapchat withholds the meta tags from
    # some clients -- CI gets a page with no description and no og:image, while
    # the same request from a laptop gets both -- so bio and image are extracted
    # when offered but cannot be required. The snapcode host moves too
    # (app.snapchat.com -> gcp.api.snapchat.com), hence the match on shape.
    assert info.get('username') == 'teamsnapchat'
    assert info.get('fullname') == 'Team Snapchat'
    assert info.get('url') == 'https://www.snapchat.com/@teamsnapchat'


@pytest.mark.github_failed
def test_bio_site():
    """Bio Site"""
    info = extract(parse('https://bio.site/Fish')[0])

    assert info.get('uid') == '900C1C86-7397-438A-A4BB-D5201C13A943'
    assert info.get('username') == 'Fish'
    assert info.get('fullname') == 'F.B_Studio'
    assert info.get('bio') == '-\n平價男女裝｜飾品｜生活小物 \n𝐹𝑖𝑠ℎ.𝑏𝑎𝑒 𝑠𝑡𝑢𝑑𝑖𝑜 ✔︎\n'
    assert info.get('image') == 'https://media.bio.site/sites/7pQNVV5qXgtSrGyhMQd8eY/qYkypfu4hmxAKnufxJqfQc.png'
    assert info.get('image_bg') == 'https://media.bio.site/sites/7pQNVV5qXgtSrGyhMQd8eY/oqtWruzh467NWyWAJEbjRf.png'
    assert info.get('created_at') == '2022-03-03 09:24:42 UTC'
    assert info.get('updated_at') == '2022-10-16 11:59:42 UTC'
    assert info.get('instagram_username') == 'fish_bae148'
    assert 'https://www.instagram.com/fish_bae148' in info.get('links')
    assert 'https://shopee.tw/kissyoumybaby' in info.get('links')
    assert 'social_links' not in info


def test_faceit_api():
    """Faceit API"""
    info = extract(parse('https://www.faceit.com/api/users/v1/nicknames/simple')[0])

    assert info.get('uid') == 'c55fb0f8-e3d9-4fc0-b3fa-f2878513e588'
    assert info.get('username') == 'simple'
    assert info.get('country_code') == 'BJ'
    assert info.get('created_at') == '2018-08-02 10:46:27.703000+00:00'
    assert info.get('friends_count', '').isdigit()
    assert info.get('faceit_game') == 'cs2'
    assert info.get('faceit_region') == 'EU'
    assert info.get('faceit_elo', '').isdigit()
    assert info.get('faceit_skill_level', '').isdigit()
    assert info.get('steam_id') == '76561198838222710'
    assert info.get('steam_nickname') == 'kr1pton'
    assert info.get('social_links') == "{'twitch': 'umarooff'}"
    assert 'faceit-cdn.net' in info.get('image', '')
    assert 'faceit-cdn.net' in info.get('image_bg', '')


def test_fansly_api():
    """Fansly API"""
    info = extract(parse('https://apiv2.fansly.com/api/v1/account?usernames=karpathy')[0])

    assert info.get('uid') == '913584311872020480'
    assert info.get('username') == 'karpathy'


def test_osu():
    """osu!"""
    info = extract(parse("https://osu.ppy.sh/users/peppy")[0])

    assert info.get("uid") == "2"
    assert info.get("username") == "peppy"
    assert info.get("country") == "Australia"
    assert info.get("country_code") == "AU"
    # osu! spells the same instant as "...12Z" now and as "...12+00:00" before,
    # so the suffix is theirs to change and the instant is what we assert
    assert info.get("created_at").startswith("2007-08-28T03:09:12")


def test_lens_account():
    """Lens (Hey/Orb/Buttrfly) account"""
    # Real wire response from POST https://api.lens.xyz/graphql (compact JSON,
    # no spaces after colons — Maigret feeds this body straight to extract()).
    body = '{"data":{"account":{"address":"0x6a0DD735C2a2Ad6514E7dCBC854efC01228BeFE4","username":{"localName":"paulburke","namespace":"0x1aA55B9042f08f45825dC4b651B64c9F98Af4615"},"score":9996,"metadata":{"name":"Paul Burke","bio":"developer","picture":"https://ik.imagekit.io/lens/pic.webp","coverPicture":"https://ik.imagekit.io/lens/cover.png","attributes":[{"key":"location","value":"New York City","type":"STRING"},{"key":"website","value":"https://paulburke.co","type":"STRING"},{"key":"x","value":"ipaulpro","type":"STRING"},{"key":"timestamp","value":"2025-04-13T11:48:59.187Z","type":"STRING"}]},"createdAt":"2022-05-18T13:43:42+00:00"}}}'
    info = extract(body)

    assert info.get("uid") == "0x6a0DD735C2a2Ad6514E7dCBC854efC01228BeFE4"
    assert info.get("username") == "paulburke"
    assert info.get("lens_namespace") == "0x1aA55B9042f08f45825dC4b651B64c9F98Af4615"
    assert info.get("fullname") == "Paul Burke"
    assert info.get("bio") == "developer"
    assert info.get("image") == "https://ik.imagekit.io/lens/pic.webp"
    assert info.get("image_bg") == "https://ik.imagekit.io/lens/cover.png"
    assert info.get("location") == "New York City"
    assert info.get("website") == "https://paulburke.co"
    assert info.get("twitter_username") == "ipaulpro"
    assert info.get("lens_score") == "9996"
    assert info.get("created_at") == "2022-05-18 13:43:42+00:00"


def test_lens_account_absent():
    """Lens (Hey/Orb/Buttrfly) account"""
    # Missing account -> {"data":{"account":null}}; scheme must not fire.
    assert extract('{"data":{"account":null}}') == {}
def test_huggingface_api_e2e():
    """HuggingFace API"""
    info = extract(parse('https://huggingface.co/api/users/julien-c/overview')[0])

    assert info.get('username') == 'julien-c'
    assert info.get('fullname')
    assert info.get('bio')
    assert info.get('created_at')
    assert 'cdn-avatars.huggingface.co' in info.get('image', '')
    assert int(info.get('huggingface_models', -1)) >= 0
    assert int(info.get('huggingface_datasets', -1)) >= 0
    assert int(info.get('huggingface_spaces', -1)) >= 0
    assert int(info.get('follower_count', -1)) > 0
    assert int(info.get('following_count', -1)) >= 0


def test_hackernews():
    """HackerNews"""
    html = '<tr class="athing"><td valign="top">user:</td><td timestamp="1160418092"><a href="user?id=pg" class="hnuser">pg</a></td></tr><tr><td valign="top">created:</td><td><span class="age"><a href="front?day=2006-10-09&birth=pg">October 9, 2006</a></span></td></tr><tr><td valign="top">karma:</td><td>157316</td></tr><tr><td valign="top">about:</td><td style="overflow:hidden">Bug fixer.</td></tr>'
    info = extract(html)

    assert info.get('username') == 'pg'
    assert '2006' in info.get('created_at', '')
    assert int(info.get('karma', -1)) > 100000
    assert info.get('bio') == 'Bug fixer.'

@pytest.mark.skip(reason="down")  # DNS resolves, nothing answers on 80 or 443
def test_teletype():
    """Teletype"""
    info = extract(parse('https://teletype.in/@johndoe')[0])

    assert info.get('uid') == '133496'
    assert info.get('username') == 'johndoe'
    assert info.get('fullname') == 'John Doe'
    assert info.get('image') == 'https://teletype.in/files/f4/f418d759-3732-429c-b28b-dbcc498560d0.png'
    assert info.get('is_verified') == 'False'


@pytest.mark.skip(reason="cloudflare")
def test_gdbrowser_api_e2e():
    """GDBrowser API"""
    info = extract(parse('https://gdbrowser.com/api/profile/john')[0])

    assert info.get('username') == 'John'
    assert info.get('uid') == '3158367'
    assert info.get('gd_account_id') == '2103'


def test_streamelements_api_e2e():
    """StreamElements API"""
    info = extract(parse('https://api.streamelements.com/kappa/v2/channels/john')[0])

    assert info.get('uid') == '5b02f77a398dff6c3fbd887d'
    assert info.get('username') == 'john'
    assert info.get('fullname') == 'John'
    assert info.get('provider') == 'youtube'
    assert info.get('provider_id') == 'UC_j3Wd_7i1mgyoxnU7_yFfg'


def test_streamlabs_api_e2e():
    """Streamlabs API"""
    info = extract(parse('https://streamlabs.com/api/v6/user/john')[0])

    assert info.get('uid') == '4350278'
    assert info.get('primary_account_type') == 'youtube_account'
    assert info.get('primary_account_id') == 'UCzzotlhxYmISG-HUidWa8VA'


@pytest.mark.github_failed
def test_donatty_api_e2e():
    """Donatty API"""
    info = extract(parse('https://api.donatty.com/users/find/john')[0])

    assert info.get('uid')
    assert info.get('username') == 'john'
    assert info.get('fullname')
    assert info.get('twitch_url')
    assert info.get('created_at')


@pytest.mark.github_failed
def test_visnesscard_api_e2e():
    """VisnessCard API"""
    import requests as req
    r = req.get('https://my.visnesscard.com/Home/GetCard/JOHN', timeout=10)
    info = extract(r.text)

    assert info.get('uid') == '6700'
    assert info.get('username') == 'JOHN'
    assert info.get('fullname') == 'JOHN SMITH'
    assert info.get('email')
    assert info.get('company') == 'GRINDTIME FITNESS'
    assert 'Detroit' in info.get('location', '')


def test_nodebb_api():
    """NodeBB API"""
    # Second board to go down under this test: NodeBB runs on self-hosted
    # forums only and its own community site sits behind Cloudflare, so there
    # is no flagship instance to lean on. The rule of thumb that is left is a
    # founder account (uid 1) on a board with years of posts behind it.
    url, _ = mutate_url('https://efelsefe.com/user/phi')[0]
    info = extract(parse(url, timeout=15)[0])
    assert info.get('_extractor') == 'NodeBB API'
    assert info.get('uid') == '1'
    assert info.get('username') == 'phi'
    assert info.get('created_at') == '2022-01-02 18:27:05.595 UTC'
    assert int(info.get('posts_count')) >= 2301


def test_discourse_api():
    """Discourse API"""
    # a host that is not in the url_hints list — the mutation has to carry it
    url, _ = mutate_url('https://discuss.python.org/u/hugovk')[0]
    info = extract(parse(url)[0])

    assert info.get('uid') == '358'
    assert info.get('username') == 'hugovk'
    assert info.get('trust_level')
    assert info.get('created_at')


def test_discourse_html_profile():
    """Discourse HTML profile"""
    # the HTML shell, which is all that is left when an instance closes its API
    info = extract(parse('https://forum.djangoproject.com/u/carltongibson')[0])

    assert info.get('username') == 'carltongibson'
    assert info.get('bio')
    assert 'user_avatar' in info.get('image', '')


def test_xenforo():
    """XenForo"""
    # the URL shape maigret stores: a member search that redirects to the profile
    info = extract(parse('https://nullcave.club/members/?username=lomba_ii')[0])

    assert info.get('uid') == '36147'
    assert info.get('username') == 'lomba_II'  # as shown in the member header; the URL slug is lower-cased
    # XenForo renders times in the viewer's timezone, so only the date is stable
    assert info.get('created_at', '').startswith('2024-01-3')
    assert info.get('posts_count', '').isdigit()


@pytest.mark.github_failed  # the member list answers runners without the member row
def test_phpbb():
    """phpBB"""
    # the URL shape maigret stores for boards that let anyone read the member
    # list: the list filtered by name, which answers with the one exact match
    info = extract(parse('https://forums.mozfr.org/memberlist.php?username=geckozonefr')[0])

    assert info.get('uid') == '2'
    assert info.get('username') == 'geckozonefr'
    assert info.get('posts_count', '').isdigit()
    # the join date comes as the board renders it, in the board's own language
    assert info.get('created_at', '').startswith('10 juin 2003')


def test_phpbb_author_search():
    """phpBB"""
    # the other shape maigret stores: the member's posts, each headed by the
    # profile link. Besides the identity it shows the latest posts and the hit count.
    info = extract(parse('https://forum.openoffice.org/en/forum/search.php?author=alex')[0])

    assert info.get('uid') == '1743'
    assert info.get('username') == 'alex'
    assert info.get('last_posts_count') == '5'
    assert info.get('posts_count') == '5'
    assert info.get('latest_activity_at') == 'Wed Jan 28, 2009 11:39 pm'
    assert 'Writer' in info.get('forums')
    assert '[Solved] Hide footnotes automatically' in info.get('topics')


def test_gitea_forgejo():
    """Gitea / Forgejo"""
    # gitea.com runs Gitea itself; the same scheme covers every Forgejo instance
    info = extract(parse('https://gitea.com/lunny')[0])

    assert info.get('username') == 'lunny'
    assert info.get('fullname') == 'Lunny Xiao'
    assert info.get('created_at') == '2018-11-27T17:33:38Z'
    assert info.get('image', '').startswith('https://gitea.com/avatars/')
    assert info.get('follower_count', '').isdigit()
    assert info.get('following_count', '').isdigit()


def test_gitea_1_21_and_older():
    """Gitea 1.21 and older"""
    # an instance still on 1.21, whose profile page has no #profile-avatar-card
    info = extract(parse('https://git.nora.codes/nora')[0])

    assert info.get('_extractor') == 'Gitea 1.21 and older'
    assert info.get('username') == 'nora'
    assert info.get('created_at') == '2019-01-23T19:18:14Z'
    assert info.get('website') == 'https://nora.codes'
    assert info.get('image', '').startswith('https://git.nora.codes/avatars/')
    assert info.get('follower_count', '').isdigit()


def test_bbpress():
    """bbPress"""
    # the WordPress support forums are the largest bbPress board there is, and
    # the only reason this account is the fixture: it was opened in 2003 and the
    # board prints that date outright, where bbPress core prints "N years ago"
    info = extract(parse('https://wordpress.org/support/users/matt/', timeout=15)[0])

    assert info.get('_extractor') == 'bbPress'
    assert info.get('username') == 'matt'
    assert info.get('fullname') == 'Matt Mullenweg'
    assert info.get('created_at') == 'April 4th, 2003'
    # the role is in the board's own language, and this board speaks English
    assert info.get('role') == 'Keymaster'
    assert info.get('topics_count', '').isdigit()
    # the counter is printed with a thousands separator at this size
    assert int(info.get('replies_count')) > 1000
    # Gravatar serves a sha256 of the address here; taking the first half of it
    # for an md5 is what the postprocessor used to do
    assert len(info.get('gravatar_email_sha256_hash', '')) == 64
    assert info.get('gravatar_url', '').endswith(info.get('gravatar_email_sha256_hash', 'x'))


def test_buddypress():
    """BuddyPress"""
    # the project's own site, and a lead developer's account on it: the member
    # stopped posting in 2020, so the last-activity stamp no longer moves
    info = extract(parse('https://buddypress.org/members/boonebgorges/', timeout=15)[0])

    assert info.get('_extractor') == 'BuddyPress'
    assert info.get('uid') == '2881701'
    assert info.get('username') == 'boonebgorges'
    # the title reads "Boone Gorges \u00b7 BuddyPress.org"; the board's name is not part of it
    assert info.get('fullname') == 'Boone Gorges'
    assert info.get('latest_activity_at') == '2020-04-21T20:05:45+0000'
    # the avatar is linked without a scheme here, and is given back with one
    assert info.get('image', '').startswith('https://www.gravatar.com/avatar/')


def test_vanilla():
    """Vanilla"""
    # a studio forum that has run Vanilla for years, which is the point of
    # picking it; its theme drops the About panel, so only the identity is here
    info = extract(parse('https://forums.beamdog.com/profile/JuliusBorisov', timeout=15)[0])

    assert info.get('_extractor') == 'Vanilla'
    assert info.get('username') == 'JuliusBorisov'
    assert info.get('image', '').startswith('https://forums.beamdog.com/uploads/')


# Some GitHub runners get a page without the profile (five failures on
# 19.12.2026 across three Python versions, each after three reruns), while
# the same request from our own machine succeeds every time. test_vanilla
# still covers the scheme in CI.
@pytest.mark.github_failed
def test_vanilla_about_panel():
    """Vanilla"""
    # a board that leaves Vanilla's About panel in place. Its labels are the
    # board's own words, so everything below is read by class, and the dates
    # come from the <time> element rather than the text beside it
    info = extract(parse('https://vintagemoviepostersforum.com/profile/David', timeout=15)[0])

    assert info.get('username') == 'David'
    assert info.get('created_at') == '2014-03-29T05:33:15+00:00'
    assert info.get('latest_activity_at') == '2020-07-27T20:57:44+00:00'
    assert info.get('role') == 'Member'
    assert info.get('visits_count', '').isdigit()


def test_mediawiki_api():
    """MediaWiki API"""
    # the /w/ candidate is the one Wikipedia answers; the root one 404s
    # the mutation carries the descriptive User-Agent Wikimedia's policy asks for
    url, headers = [m for m in mutate_url('https://en.wikipedia.org/wiki/User:Jimbo_Wales') if '/w/api.php' in m[0]][0]
    info = extract(parse(url, headers=headers)[0])

    assert info.get('uid') == '24'
    assert info.get('username') == 'Jimbo Wales'
    assert info.get('created_at') == '2001-03-27T20:47:31Z'
    assert 'founder' in info.get('groups', '')


def test_mediawiki_user_page():
    """MediaWiki user page"""
    # what maigret reads without --enrich: the page it already fetches
    info = extract(parse('https://wiki.openstreetmap.org/User:Leijurv')[0])

    assert info.get('username') == 'Leijurv'


def _bunq_me_profile(username):
    """POST the bunq.me fundraiser-profile lookup (parse() only does GET)."""
    import requests

    resp = requests.post(
        'https://api.bunq.me/v1/bunqme-fundraiser-profile',
        json={'pointer': {'type': 'URL', 'value': f'https://bunq.me/{username}'}},
        headers={**HEADERS, 'X-Bunq-Client-Request-Id': 'socid_extractor'},
        timeout=10,
    )
    return resp.text, resp.status_code


@pytest.mark.rate_limited  # the API now answers 484 with a reCAPTCHA v3 challenge
def test_bunq_me_api():
    """bunq.me API"""
    import re

    body, status = _bunq_me_profile('ali')
    assert status == 200
    info = extract(body)

    # Shape-only assertions: this is a private person's payment profile, so no
    # names, photos or account numbers are hard-coded here.
    assert re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', info.get('uid', ''))
    assert info.get('username', '').lower() == 'ali'
    assert info.get('fullname')
    assert info.get('image', '').startswith('https://')
    supported = {'DE', 'FR', 'IE', 'ES', 'IT', 'NL'}
    assert info.get('country_code') in supported
    assert re.fullmatch(r'[A-Z]{2}\d{2}[A-Z0-9]{10,30}', info.get('iban', ''))
    assert info.get('iban')[:2] in supported
    assert info.get('bunq_invite_username')
    assert info.get('account_type')

    body, status = _bunq_me_profile('noonewouldeverusethis7')
    assert status == 404
    assert extract(body) == {}


@pytest.mark.rate_limited  # Tweakers answers datacenter IPs (CI runners) with 429s
def test_tweakers():
    """Tweakers profile"""
    url, add_headers = mutate_url('https://tweakers.net/gallery/femme')[0]
    info = extract(parse(url, headers=add_headers)[0])

    assert info.get('uid') == '1'
    assert info.get('username') == 'Femme'
    assert info.get('fullname') == 'Femme Taken'
    assert info.get('created_at') == '1999-06-11'
    assert info.get('birthday') == '1979-08-17'
    assert info.get('location') == 'Bronckhorst'
    assert info.get('website') == 'https://loqio.nl'
    assert '/u/1/' in info.get('image')
    assert int(info.get('karma')) > 400000
    assert int(info.get('posts_count')) > 20000


def test_smf_profile():
    """SMF profile"""
    info = extract(parse('https://forum.crazy-orc.org/index.php?action=profile;user=ManuDevil')[0])

    assert info.get('uid') == '1'
    assert info.get('username') == 'ManuDevil'
    assert info.get('website') == 'https://www.manudevil.com'
    assert 'https://www.github.com/ManuDevil' in info.get('links')
    assert info.get('created_at') == '08 Mars 2007 à 20:46:52'
    assert int(info.get('posts_count')) > 6000


def test_invision_find_member():
    """Invision findMember API"""
    url = 'https://www.scienceforums.net/index.php?app=core&module=system&controller=ajax&do=findMember&input=mar'
    info = extract(parse(url)[0], request_url=url)

    assert info.get('uid') == '22122'
    assert info.get('username') == 'mar'
    assert info.get('role') == 'New Members'


# Some GitHub runners cannot reach the board (a failed assertion on #332 and
# a connect timeout on #333 on 19.12.2026, each after three reruns), while our
# own machine gets the answer in 0.2 s every time. The fixture test in
# test_socid_improvements.py covers the scheme in CI.
@pytest.mark.github_failed
def test_mybb_get_users():
    """MyBB get_users API"""
    url = 'https://alfa-power.de/xmlhttp.php?action=get_users&query=admin'
    info = extract(parse(url)[0], request_url=url)

    assert info.get('uid') == '1'
    assert info.get('username') == 'admin'


def test_flarum_user():
    """Flarum user"""
    info = extract(parse('https://forum.id-extras.com/u/Ariel')[0])

    assert info.get('uid') == '270'
    assert info.get('username') == 'Ariel'
    assert info.get('created_at') == '2022-09-21T14:40:39+00:00'
    assert 'Admin' in info.get('groups')
    assert int(info.get('posts_count')) > 1000


# Two of five GitHub runners timed out connecting to emc.wiki on #343
# (19.12.2026, each after three reruns); our own machine gets the page in
# 0.6 s every time. The fixture test covers the scheme in CI.
@pytest.mark.github_failed
def test_discuz_space():
    """Discuz! space"""
    info = extract(parse('https://www.emc.wiki/home.php?mod=space&username=zxw')[0])

    assert info.get('uid') == '1'
    assert info.get('username') == 'zxw'
    assert info.get('created_at') == '2011-11-18 20:44'
    assert '管理员' in info.get('groups')


def test_phpbb_subsilver2():
    """phpBB (subsilver2)"""
    info = extract(parse('http://www.reichmann.it/foren/memberlist.php?username=Bionic')[0])

    assert info.get('uid') == '7'
    assert info.get('username') == 'Bionic'
    assert info.get('role') == 'Site Admin'


@pytest.mark.rate_limited  # profile data is missing from pages served to GitHub Actions
def test_partyflock_user():
    """Partyflock user"""
    info = extract(parse('https://partyflock.nl/user/adam')[0])

    assert info.get('uid') == '1394837'
    assert info.get('username') == 'Adam'
    assert info.get('city') == 'Leusden'
    assert info.get('location') == 'Leusden, Utrecht'
    assert info.get('country') == 'Nederland'
    assert info.get('created_at') == '2016-08-14 09:01'
    assert int(info.get('partyflock_events_count')) >= 4


def test_younow_broadcast_info_api():
    """YouNow broadcast info API"""
    info = extract(parse('https://api.younow.com/php/api/broadcast/info/user=blue/')[0])

    assert info.get('uid') == '1520408'


def test_newsifier_user():
    """Newsifier user"""
    info = extract(parse('https://www.f1maximaal.nl/user/Supermax-')[0])

    assert info.get('uid') == '5080'
    assert info.get('username') == 'Supermax-'
    assert 'newsifier' in info.get('image')
    assert int(info.get('likes_count')) > 14000
    assert info.get('latest_activity_at').endswith('Z')


def test_pepper_user():
    """Pepper user"""
    info = extract(parse('https://www.mydealz.de/profile/blue')[0])

    assert info.get('uid') == '1626506'
    assert info.get('username') == 'blue'
    assert info.get('created_at') == '2020-06-26 09:55:14 UTC'
    assert info.get('is_private') == 'False'


def test_pixelfed_profile():
    """Pixelfed profile"""
    info = extract(parse('https://fotofed.nl/ruud')[0])

    assert info.get('uid') == '401382138514382849'
    assert info.get('username') == 'ruud'
    assert info.get('fullname')
    assert int(info.get('follower_count')) > 0


@pytest.mark.rate_limited  # Cloudflare challenges plain requests now and then
# Since 23.12.2026 Cloudflare answers clients without a browser TLS
# fingerprint with a "Just a moment..." challenge.
@pytest.mark.github_failed
def test_escapetalk_profile():
    """Escapetalk profile"""
    curl_requests = pytest.importorskip('curl_cffi.requests')
    response = curl_requests.get('https://escapetalk.nl/profiel/ironval', impersonate='chrome', timeout=30)
    if response.status_code == 403:
        pytest.skip('Escapetalk answered with a Cloudflare challenge')
    info = extract(response.text)

    assert info.get('username') == 'Ironval'
    assert info.get('created_at') == '2022-11-01'
    assert int(info.get('escapetalk_rooms_count')) > 0


def test_frfans_profile():
    """FR-Fans profile"""
    info = extract(parse('https://www.fr-fans.nl/profiel/feyenaarder')[0])

    assert info.get('username') == 'feyenaarder'
    assert info.get('created_at') == '2021-08-27'
    assert 'latest_activity_at' not in info


def test_bierista_profile():
    """Bierista profile"""
    info = extract(parse('https://bierista.nl/profiles/finja.oldenhage')[0])

    assert info.get('username') == 'finja.oldenhage'
    assert info.get('fullname') == 'Finja Oldenhage'
    assert info.get('location')


def test_phpbb_profile_without_guest_search():
    """phpBB profile on a board that hides search from guests"""
    info = extract(parse('https://www.ovinnederland.nl/memberlist.php?mode=viewprofile&u=71')[0])

    assert info.get('uid') == '71'
    assert info.get('username') == 'Meltrain'
    assert info.get('created_at')
# Discogs answers anything that is not a browser TLS handshake with a Cloudflare
# challenge; maigret gets the page through curl_cffi. The fixture test in
# test_socid_improvements.py covers the scheme offline.
@pytest.mark.rate_limited
def test_discogs_user_page():
    """Discogs user page"""
    info = extract(parse('https://www.discogs.com/user/teo')[0])

    assert info.get('username') == 'teo'
    assert info.get('fullname') == 'Kevin Lewandowski'
    assert info.get('is_employee') == 'True'
    assert info.get('location') == 'Portland, Oregon, USA'
    assert info.get('created_at') == '2000-10-12 00:00:00 UTC'
    assert info.get('bio').startswith('Discogs founder.')
    assert int(info.get('discogs_collection_count')) > 1000


# Bandcamp serves GitHub's runners a page without the fan data (all five
# jobs on #349 got no uid, each after three reruns); from a residential IP the
# page has it every time. The fixture test covers the scheme in CI.
@pytest.mark.github_failed
def test_bandcamp_fan():
    """Bandcamp fan"""
    info = extract(parse('https://bandcamp.com/alex')[0])

    assert info.get('uid') == '161'
    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'Alex'
    assert info.get('location') == 'Sydney, Australia'
    assert info.get('image') == 'https://f4.bcbits.com/img/0015737555_10.jpg'
    assert int(info.get('bandcamp_collection_count')) > 100
    assert int(info.get('bandcamp_following_artists_count')) > 100


def test_openstreetmap_user():
    """OpenStreetMap user"""
    info = extract(parse('https://www.openstreetmap.org/user/Steve')[0])

    assert info.get('uid') == '1'
    assert info.get('username') == 'Steve'
    assert info.get('created_at') == '2005-09-13 00:00:00 UTC'
    assert int(info.get('edit_count')) >= 1184
    assert int(info.get('osm_traces_count')) >= 23


@pytest.mark.rate_limited  # Cloudflare; maigret fetches it through curl_cffi
def test_pexels_user():
    """Pexels user"""
    info = extract(parse('https://www.pexels.com/@jess')[0])

    assert info.get('uid') == '1236348'
    assert info.get('username') == 'Jess'
    assert info.get('fullname') == 'Jessica Wen'
    assert int(info.get('views_count')) > 30000


@pytest.mark.rate_limited  # Cloudflare; maigret fetches it through curl_cffi
def test_kickstarter_profile():
    """Kickstarter profile"""
    info = extract(parse('https://www.kickstarter.com/profile/zhovner')[0])

    assert info.get('username') == 'zhovner'
    assert info.get('fullname') == 'Pavel Zhovner'
    assert int(info.get('kickstarter_backed_count')) >= 2


def test_digitalocean_community_profile():
    """DigitalOcean Community profile"""
    info = extract(parse('https://www.digitalocean.com/community/users/alex')[0])

    assert info.get('username') == 'alex'
    assert info.get('bio') == 'Syneka Marketing'
    assert info.get('created_at') == '2014-06-09T17:16:28.343Z'
    assert info.get('digitalocean_questions_count') == '1'


def test_figma_community_profile():
    """Figma Community profile"""
    info = extract(parse('https://www.figma.com/@alex')[0])

    assert info.get('uid') == '1032443'
    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'Alex Carr'
    assert 'https://aacarr.com/' in info.get('links')
    assert info.get('is_organization') == 'False'


def test_figma_community_organization():
    """Figma Community profile"""
    # organisations are an Organization in the ld+json, not a Person
    info = extract(parse('https://www.figma.com/@figma')[0])

    assert info.get('uid') == '2480257'
    assert info.get('username') == 'figma'
    assert info.get('fullname') == 'Figma Community'
    assert info.get('is_organization') == 'True'


def test_dev_community_profile():
    """DEV Community profile"""
    info = extract(parse('https://dev.to/ben')[0])

    assert info.get('uid') == '1'
    assert info.get('username') == 'ben'
    assert info.get('fullname') == 'Ben Halpern'
    assert info.get('created_at') == '2015-12-27T04:02:17Z'
    assert info.get('twitter_username') == 'bendhalpern'
    assert info.get('github_username') == 'benhalpern'


def test_strava_athlete():
    """Strava athlete"""
    info = extract(parse('https://www.strava.com/athletes/6063')[0])

    assert info.get('uid') == '6063'
    assert info.get('fullname') == 'Alex Mather'
    assert info.get('country') == 'United States'


def test_note_profile():
    """note profile"""
    info = extract(parse('https://note.com/alex')[0])

    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'アレックス'
    assert info.get('created_at') == '2014-04-07T19:29:51.000+09:00'
    assert info.get('twitter_username') == 'aonsager'


@pytest.mark.github_failed
def test_ultimate_guitar_profile():
    """Ultimate Guitar profile"""
    info = extract(parse('https://www.ultimate-guitar.com/u/alex')[0])

    assert info.get('uid') == '61211'
    assert info.get('username') == 'alex'
    assert info.get('created_at') == '2003-10-21T14:14:40-04:00'


def test_laracasts_profile():
    """Laracasts profile"""
    info = extract(parse('https://laracasts.com/@JeffreyWay')[0])

    assert info.get('uid') == '1770'
    assert info.get('username') == 'JeffreyWay'
    assert info.get('fullname') == 'Jeffrey Way'
    assert info.get('twitter_username') == 'jeffrey_way'
    assert info.get('github_username') == 'JeffreyWay'
    assert int(info.get('level')) >= 59


@pytest.mark.rate_limited  # Cloudflare; maigret fetches it through curl_cffi
def test_genius_user():
    """Genius user"""
    info = extract(parse('https://genius.com/alex')[0])

    assert info.get('uid') == '74'
    assert info.get('username') == 'alex'
    assert int(info.get('reputation')) >= 111


def test_speaker_deck_profile():
    """Speaker Deck profile"""
    info = extract(parse('https://speakerdeck.com/alex')[0])

    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'Alex Gaynor'
    assert int(info.get('posts_count')) >= 23
    assert info.get('is_pro') == 'False'


def test_speaker_deck_profile_pro():
    """Speaker Deck profile"""
    # PRO accounts carry a badge in front of the username
    info = extract(parse('https://speakerdeck.com/jnunemaker')[0])

    assert info.get('username') == 'jnunemaker'
    assert info.get('fullname') == 'John Nunemaker'
    assert info.get('is_pro') == 'True'
    assert int(info.get('posts_count')) >= 32


def test_hackerone_profile():
    """HackerOne profile"""
    info = extract(parse('https://hackerone.com/nahamsec')[0])

    assert info.get('username') == 'nahamsec'
    assert info.get('image').startswith('https://profile-photos.hackerone-user-content.com/')


def test_crates_io_user_api():
    """crates.io user API"""
    info = extract(parse('https://crates.io/api/v1/users/alex')[0])

    assert info.get('uid') == '163'
    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'Alex Gaynor'
    assert info.get('github_username') == 'alex'


def test_crates_io_user_mutation():
    """crates.io user API"""
    assert mutate_url('https://crates.io/users/alex') == [('https://crates.io/api/v1/users/alex', set())]


@pytest.mark.github_failed
def test_musicbrainz_editor():
    """MusicBrainz editor"""
    info = extract(parse('https://musicbrainz.org/user/reosarevok')[0])

    assert info.get('username') == 'reosarevok'
    assert info.get('created_at') == '2007-05-31 16:05 UTC'
    assert 'Auto-editor' in info.get('role')
    assert int(info.get('edit_count')) > 3000000


@pytest.mark.rate_limited  # Cloudflare; maigret fetches it through curl_cffi
def test_speedrun_user():
    """Speedrun.com user"""
    info = extract(parse('https://www.speedrun.com/users/3Tau')[0])

    assert info.get('uid') == 'pj0rkpwj'
    assert info.get('username') == '3Tau'
    assert info.get('created_at') == '2019-04-06 03:03:57 UTC'
    assert int(info.get('speedrun_runs_count')) >= 10


def test_rubygems_profile():
    """RubyGems profile"""
    info = extract(parse('https://rubygems.org/profiles/tenderlove')[0])

    assert info.get('uid') == '207'
    assert info.get('username') == 'tenderlove'
    assert int(info.get('rubygems_gems_count')) > 100


# LinkedIn sends anonymous clients it distrusts a 999 instead of the page.
@pytest.mark.rate_limited
def test_linkedin_public_profile():
    """LinkedIn public profile"""
    info = extract(parse('https://www.linkedin.com/in/alex')[0])

    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'Alex Vauthey'
    assert info.get('country_code') == 'US'


def test_issuu_publisher():
    """Issuu publisher"""
    info = extract(parse('https://issuu.com/alex')[0])

    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'Yong Fan Xie'
    assert info.get('created_at') == '2025'


def test_issuu_publisher_rsc():
    """Issuu publisher"""
    # maigret asks for the React Server Components payload, not the HTML
    info = extract(parse('https://issuu.com/alex', headers={'RSC': '1'})[0])

    assert info.get('username') == 'alex'
    assert info.get('fullname') == 'Yong Fan Xie'


# Cloudflare answers anything without a browser TLS fingerprint with a 403
# challenge, from GitHub runners too; maigret fetches Vinted with curl_cffi
# (protection: tls_fingerprint), and so does this test.
@pytest.mark.github_failed
def test_vinted_member_search():
    """Vinted member search"""
    curl_requests = pytest.importorskip('curl_cffi.requests')
    url = 'https://www.vinted.co.uk/member/general/search?search_text=second_bloom'
    response = curl_requests.get(url, impersonate='chrome', timeout=30)
    if response.status_code == 403:
        pytest.skip('Vinted answered with a Cloudflare challenge')
    info = extract(response.text, request_url=url)

    assert info.get('uid') == '130465473'
    assert info.get('username') == 'second_bloom'
    assert info.get('is_business') == 'True'
    assert info.get('url') == 'https://www.vinted.co.uk/member/130465473'


def test_35photo():
    """35photo"""
    info = extract(parse('https://35photo.pro/@mike007/')[0])

    assert info.get('username') == 'mike007'


def test_adplist():
    """ADPList"""
    info = extract(parse('https://adplist.org/mentors/felix-lee')[0])

    assert info.get('username') == 'felix-lee'
    assert info.get('company') == 'ADPList'


def test_audiomack():
    """Audiomack"""
    info = extract(parse('https://audiomack.com/audiomack')[0])

    assert info.get('username') == 'audiomack'
    assert 'instagram.com/audiomack' in info.get('links')


def test_bionluk():
    """Bionluk"""
    info = extract(parse('https://bionluk.com/bionluk')[0])

    assert info.get('uid') == '6ef1b323-86e6-4624-bb2d-6b8478ace8e5'
    assert info.get('username') == 'bionluk'


def test_contra():
    """Contra"""
    info = extract(parse('https://contra.com/alex')[0])

    assert info.get('username') == 'alex'


def test_cosmos():
    """Cosmos"""
    info = extract(parse('https://www.cosmos.so/andy')[0])

    assert info.get('username') == 'andy'


@pytest.mark.skip(reason="site refuses plain requests; needs browser TLS impersonation, as maigret does")
def test_creativepool():
    """Creativepool"""
    info = extract(parse('https://creativepool.com/blue')[0])

    assert info.get('username') == 'blue'


def test_fine_art_america():
    """Fine Art America"""
    info = extract(parse('https://fineartamerica.com/profiles/david-lloyd-glover')[0])

    assert info.get('username') == 'david-lloyd-glover'
    assert 'instagram.com' in info.get('links')


def test_foriio():
    """Foriio"""
    info = extract(parse('https://www.foriio.com/yuki')[0])

    assert info.get('username') == 'yuki'


def test_fstoppers():
    """Fstoppers"""
    info = extract(parse('https://fstoppers.com/u/blue')[0])

    assert info.get('username') == 'blue'
    assert info.get('occupation') == 'Photographer'


def test_know_your_meme():
    """Know Your Meme"""
    info = extract(parse('https://knowyourmeme.com/users/don')[0])

    assert info.get('uid') == '15499'
    assert 'twitter.com' in info.get('links')


def test_leanpub():
    """Leanpub"""
    info = extract(parse('https://leanpub.com/u/theabbie')[0])

    assert info.get('username') == 'theabbie'
    assert 'github.com/theabbie' in info.get('links')


def test_luma():
    """Luma"""
    info = extract(parse('https://luma.com/user/victor')[0])

    assert info.get('username') == 'victor'
    assert 'linkedin.com' in info.get('links')


# GitHub runners get a page without the profile (#357, 23.12.2026, after three
# reruns); our own machine gets it every time.
@pytest.mark.github_failed
def test_magic_ly():
    """Magic.ly"""
    info = extract(parse('https://magic.ly/john')[0])

    assert info.get('username') == 'John'
    assert 'instagram.com' in info.get('links')


def test_musicboard():
    """Musicboard"""
    info = extract(parse('https://musicboard.app/alex')[0])

    assert info.get('uid') == 'd82e1627-02b2-4460-829f-239acd2de5a9'
    assert info.get('username') == 'alex'


def test_rutube():
    """Rutube"""
    info = extract(parse('https://rutube.ru/u/rutube/')[0])

    assert info.get('username') == 'rutube'
    assert info.get('fullname') == 'RUTUBE'


def test_slideserve():
    """SlideServe"""
    info = extract(parse('https://www.slideserve.com/blue')[0])

    assert info.get('username') == 'blue'


def test_wellfound():
    """Wellfound"""
    info = extract(parse('https://wellfound.com/u/naval')[0])

    assert info.get('username') == 'naval'
    assert 'twitter.com/naval' in info.get('links')


@pytest.mark.skip(reason="site refuses plain requests; needs browser TLS impersonation, as maigret does")
def test_werk_aan_de_muur():
    """Werk aan de Muur"""
    info = extract(parse('https://anna.werkaandemuur.nl/')[0])

    assert info.get('username') == 'anna'
    assert info.get('country_code') == 'NL'


@pytest.mark.skip(reason="site refuses plain requests; needs browser TLS impersonation, as maigret does")
def test_zillow():
    """Zillow"""
    info = extract(parse('https://www.zillow.com/profile/Maggie-Alegria/')[0])

    assert info.get('username') == 'Maggie-Alegria'


# answers 503 (maintenance) to everyone since 2027-01-02; unmark once it is back
@pytest.mark.github_failed
def test_zoomit_ir():
    """Zoomit.ir"""
    info = extract(parse('https://www.zoomit.ir/user/rezaghezi/')[0])

    assert info.get('uid') == '687e545e-eacb-4bd8-bdc0-70be06dba7e4'
    assert info.get('username') == 'rezaghezi'
    assert info.get('fullname') not in (None, 'rezaghezi')
    assert info.get('image').startswith('https://api2.zoomit.ir/media/')


def test_audius_api():
    """Audius API"""
    info = extract(parse('https://api.audius.co/v1/users/handle/deadmau5?app_name=maigret')[0])

    assert info.get('uid') == '404'
    assert info.get('username') == 'deadmau5'
    assert info.get('twitter_username') == 'deadmau5'


def test_beatsaver_api():
    """BeatSaver API"""
    info = extract(parse('https://beatsaver.com/api/users/name/joetastic')[0])

    assert info.get('uid') == '58338'
    assert info.get('username') == 'Joetastic'


def test_torre_api():
    """Torre API"""
    info = extract(parse('https://torre.ai/api/genome/bios/torrenegra')[0])

    assert info.get('uid') == '13'
    assert info.get('username') == 'torrenegra'
    assert info.get('github_username') == 'torrenegra'


def test_skool():
    """Skool"""
    info = extract(parse('https://www.skool.com/@alex')[0])

    assert info.get('uid') == '503426ff599841d8b15e32a2c08c92cd'
    assert info.get('username') == 'alex'
    assert 'youtube.com' in info.get('links')


def test_daily_dev():
    """daily.dev"""
    info = extract(parse('https://app.daily.dev/idoshamun')[0])

    assert info.get('uid') == '28849d86070e4c099c877ab6837c61f0'
    assert info.get('username') == 'idoshamun'
    assert 'github.com/idoshamun' in info.get('links')


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_cara():
    """Cara"""
    info = extract(parse('https://cara.app/loish')[0])

    assert info.get('uid') == '0290841c-47d3-4e50-9122-a854bc12f4b4'
    assert info.get('username') == 'loish'


def test_glass():
    """Glass"""
    info = extract(parse('https://glass.photo/tom')[0])

    assert info.get('uid') == '1b21a2a2-58b5-4b3c-9d29-22d9bada82ab'
    assert info.get('username') == 'tom'


def test_savee():
    """Savee"""
    info = extract(parse('https://savee.com/john/')[0])

    assert info.get('uid') == '5970f470ace78b5e43fb0330'
    assert info.get('username') == 'john'


def test_flowpage():
    """Flowpage"""
    info = extract(parse('https://www.flow.page/john')[0])

    assert info.get('uid') == '5fcf168b-0466-4d1f-aa6a-50a7dbb2e32e'
    assert info.get('username') == 'john'


@pytest.mark.skip(reason="site refuses plain requests; needs browser TLS impersonation, as maigret does")
def test_makerworld():
    """MakerWorld"""
    info = extract(parse('https://makerworld.com/en/@BambuLab')[0])

    assert info.get('uid') == '3614949154'
    assert info.get('username') == 'BambuLab'


@pytest.mark.skip(reason="site refuses plain requests; needs browser TLS impersonation, as maigret does")
def test_werkspot():
    """Werkspot"""
    info = extract(parse('https://www.werkspot.nl/profiel/jan')[0])

    assert info.get('uid') == '2677263'
    assert info.get('username') == 'jan'


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_hardcover():
    """Hardcover"""
    info = extract(parse('https://hardcover.app/@adam')[0])

    assert info.get('uid') == '1'
    assert info.get('username') == 'adam'
    assert 'github.com/adamfortuna' in info.get('links')


def test_savvycal():
    """SavvyCal"""
    info = extract(parse('https://savvycal.com/derrick')[0])

    assert info.get('uid') == 'scope_01ED74HMFGGMY24S7D0M0VCMQ4'
    assert info.get('username') == 'derrick'
    assert 'twitter.com/derrickreimer' in info.get('links')


def test_stackblitz():
    """StackBlitz"""
    info = extract(parse('https://stackblitz.com/@blue')[0])

    assert info.get('uid') == '1104391'
    assert info.get('username') == 'blue'


# Failed on all five GitHub runners on #357 (23.12.2026, each after three
# reruns) after passing there an hour earlier; our own machine gets the profile
# every time.
@pytest.mark.github_failed
def test_campsite():
    """Campsite"""
    info = extract(parse('https://campsite.bio/blue')[0])

    assert info.get('uid') == '611552f451014b2524f2907a'
    assert 'https://' in info.get('links')


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_8a_nu():
    """8a.nu"""
    info = extract(parse('https://www.8a.nu/user/adam-ondra')[0])

    assert info.get('uid') == '1476'
    assert info.get('username') == 'adam-ondra'
    assert info.get('country_code') == 'CZ'


def test_petje_af():
    """Petje af"""
    info = extract(parse('https://petje.af/alex')[0])

    assert info.get('uid') == '0zeqmh43B0AYjTiXVvHk'
    assert info.get('username') == 'alex'


def test_medal():
    """Medal"""
    info = extract(parse('https://medal.tv/u/alex')[0])

    assert info.get('uid') == '433546186'
    assert info.get('username') == 'Alex'


def test_stan_store():
    """Stan Store"""
    info = extract(parse('https://stan.store/alex')[0])

    assert info.get('username') == 'Alex'


@pytest.mark.skip(reason="site refuses plain requests; needs browser TLS impersonation, as maigret does")
def test_nexus_mods():
    """Nexus Mods"""
    info = extract(parse('https://www.nexusmods.com/profile/Dark0ne')[0])

    assert info.get('uid') == '1'
    assert info.get('username') == 'Dark0ne'
    assert info.get('created_at') == '2003-07-15T17:01:46Z'


@pytest.mark.github_failed
def test_lit_link():
    """lit.link"""
    info = extract(parse('https://lit.link/en/alex')[0])

    assert info.get('uid') == 'dc60eb7b-3e01-4564-9ddf-b90867bb6643'
    assert info.get('username') == 'alex'
    assert 'instagram.com' in info.get('links')


def test_donatik():
    """Donatik"""
    info = extract(parse('https://gypsyjitsu.donatik.ua/')[0])

    assert info.get('uid') == 'af42c000-edb1-49cb-b2f0-6e1320e052af'
    assert info.get('username') == 'gypsyjitsu'
    assert 'twitch.tv' in info.get('links')


def test_udio():
    """Udio"""
    info = extract(parse('https://www.udio.com/creators/john')[0])

    assert info.get('uid') == '52b07df3-52a0-4a29-9271-b3a7133ec9f3'
    assert info.get('username') == 'john'


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_whatnot():
    """Whatnot"""
    info = extract(parse('https://www.whatnot.com/user/john')[0])

    assert info.get('uid') == '196'
    assert info.get('username') == 'john'


def test_frontend_mentor():
    """Frontend Mentor"""
    info = extract(parse('https://www.frontendmentor.io/profile/artimys')[0])

    assert info.get('uid') == '5f6a7bee70aa013252de7007'
    assert info.get('username') == 'artimys'
    assert info.get('github_username') == 'artimys'


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_inkitt():
    """Inkitt"""
    info = extract(parse('https://www.inkitt.com/AidenIsObsessed')[0])

    assert info.get('uid') == '5592961'
    assert info.get('username') == 'AidenIsObsessed'


def test_webtoon():
    """WEBTOON"""
    info = extract(parse('https://www.webtoons.com/en/creator/alex')[0])

    assert info.get('uid') == 'tg6o1h'
    assert info.get('username') == 'Alex'


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_haunt_gg():
    """haunt.gg"""
    info = extract(parse('https://haunt.gg/john')[0])

    assert info.get('uid') == '2912'
    assert info.get('username') == 'john'


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_bio_link():
    """Bio Link"""
    info = extract(parse('https://bio.link/john')[0])

    assert info.get('username') == 'john'
    assert 'instagram.com' in info.get('links')


def test_choko_link():
    """Choko.Link"""
    info = extract(parse('https://choko.link/ForgedSteelTools')[0])

    assert info.get('username') == 'ForgedSteelTools'
    assert 'instagram.com/forgedsteeltools' in info.get('links')


# GitHub runners get a page without the profile (#357, 23.12.2026, after three
# reruns); our own machine gets it every time.
@pytest.mark.github_failed
def test_the_storygraph():
    """The StoryGraph"""
    info = extract(parse('https://app.thestorygraph.com/profile/nadia')[0])

    assert info.get('username') == 'nadia'
    assert 'instagram.com/nodunayo' in info.get('links')


def test_lospec():
    """Lospec"""
    info = extract(parse('https://lospec.com/skeddles')[0])

    assert info.get('uid') == '5cec1aa58bfeca233f9b1e95'
    assert info.get('username') == 'skeddles'
    assert 'instagram.com/skeddles' in info.get('links')


@pytest.mark.skip(reason="site refuses plain requests; needs browser TLS impersonation, as maigret does")
def test_payhip():
    """Payhip"""
    info = extract(parse('https://payhip.com/alex')[0])

    assert info.get('username') == 'alex'
    assert 'twitter.com' in info.get('links')


def test_changelog():
    """Changelog"""
    info = extract(parse('https://changelog.com/person/blue')[0])

    assert info.get('fullname') == 'David Blue'
    assert 'github.com' in info.get('links')


def test_replicate():
    """Replicate"""
    info = extract(parse('https://replicate.com/andreasjansson')[0])

    assert info.get('username') == 'andreasjansson'
    assert 'github.com/andreasjansson' in info.get('links')


def test_dorahacks():
    """DoraHacks"""
    info = extract(parse('https://dorahacks.io/hacker/alex')[0])

    assert info.get('username') == 'alex'


@pytest.mark.skip(reason="Cloudflare refuses the requests client (403); maigret gets the page")
def test_indie_hackers():
    """Indie Hackers"""
    info = extract(parse('https://www.indiehackers.com/csallen')[0])

    assert info.get('username') == 'csallen'
    assert 'github.com/courthead' in info.get('links')


def test_hearthis_at():
    """hearthis.at"""
    info = extract(parse('https://hearthis.at/shawne/')[0])

    assert info.get('username') == 'shawne'
    assert 'facebook.com' in info.get('links')


def test_guns_lol():
    """guns.lol"""
    info = extract(parse('https://guns.lol/john')[0])

    assert info.get('uid') == '2081043'
    assert info.get('username') == 'john'


def test_itaku_api():
    """Itaku API"""
    info = extract(parse('https://itaku.ee/api/user_profiles/luna/')[0])

    assert info.get('uid') == '2384'
    assert info.get('username') == 'luna'


def test_onlylinks():
    """OnlyLinks"""
    info = extract(parse('https://onlylinks.com/onlylinks')[0])

    assert info.get('uid') == '26216'
    assert info.get('username') == 'onlylinks'
    assert 'instagram.com/onlylinkscom' in info.get('links')


def test_f2f():
    """F2F"""
    info = extract(parse('https://f2f.com/f2f/')[0])

    assert info.get('username') == 'f2f'


def test_sofurry():
    """SoFurry"""
    info = extract(parse('https://sofurry.com/u/toumal')[0])

    assert info.get('username') == 'Toumal'
    assert 'furaffinity.net/user/Toumal' in info.get('links')


def test_peertube_api():
    """PeerTube API"""
    body, status = parse('https://video.blender.org/api/v1/accounts/blender', timeout=10)
    assert status == 200
    info = extract(body)

    assert info.get('_extractor') == 'PeerTube API'
    assert info.get('username') == 'blender'
    assert info.get('created_at', '').startswith('20')
    assert info.get('follower_count', '').isdigit()


def test_datalife_engine():
    """DataLife Engine"""
    # every DLE site has its own userinfo template; this one keeps the stock labels
    info = extract(parse('https://electricalschool.info/index.php?subaction=userinfo&user=admin')[0])

    assert info.get('_extractor') == 'DataLife Engine'
    assert info.get('username') == 'admin'
    assert info.get('created_at') == '2008-03-15T22:11'
    assert info.get('role')
