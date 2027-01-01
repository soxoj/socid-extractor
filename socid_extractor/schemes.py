from dateutil.parser import parse as parse_datetime_str
import html
import json
import itertools
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from .utils import *


# Sites that answer a browser User-Agent from a non-browser client with a
# challenge, but serve a client that says what it is (Wikimedia's UA policy asks
# for exactly this: https://meta.wikimedia.org/wiki/User-Agent_policy)
BOT_USER_AGENT = 'socid-extractor (+https://github.com/soxoj/socid-extractor)'


def _habr_profile(page):
    """Read the author record Habr renders into its Pinia store.

    The store is assigned to window.__PINIA_STATE__ with more script following
    on the same line, so a regex has no end to anchor on; raw_decode reads
    exactly as far as the object goes and stops there.

    Reading the store instead of a slice of it is also what keeps this working.
    The previous version matched authorRefs with a regex that required the
    record to end in a "reach" string, and Habr now sends "reach": null, which
    silently cost every field on every profile.
    """
    start = re.search(r'window\.__PINIA_STATE__\s*=\s*', page)
    if not start:
        return '{}'
    try:
        store, _ = json.JSONDecoder().raw_decode(page[start.end():])
    except ValueError:
        return '{}'
    # the alias is its own key here, next to a __ALIAS_STORE__ marker that is
    # not a user; a page about one author carries exactly one real entry
    refs = (store.get('users') or {}).get('authorRefs') or {}
    user = next((v for k, v in refs.items() if k != '__ALIAS_STORE__' and isinstance(v, dict)), None)
    return json.dumps(user) if user else '{}'


def _nodebb_profile(page):
    """Accept a NodeBB profile object, excluding errors and user listings."""
    try:
        data = json.loads(page)
    except ValueError:
        return '{}'
    if not isinstance(data, dict) or not data.get('uid') or not data.get('username'):
        return '{}'
    if not all(key in data for key in ('userslug', 'joindate', 'postcount', 'icon:bgColor', 'email:confirmed')):
        return '{}'
    return json.dumps(data)


def _flarum_user(page, request_url):
    try:
        doc = json.loads(page)
    except ValueError:
        return '{}'
    if not isinstance(doc, dict):
        return '{}'
    wanted = parse_qs(urlparse(request_url).query).get('filter[q]', [None])[0]
    if not wanted:
        return '{}'

    data = doc.get('data')
    candidates = data if isinstance(data, list) else [data] if isinstance(data, dict) else []

    for user in candidates:
        if not isinstance(user, dict):
            continue
        attributes = user.get('attributes')
        if (
            user.get('type') == 'users'
            and isinstance(attributes, dict)
            and isinstance(attributes.get('username'), str)
            and attributes['username'].casefold() == wanted.casefold()
        ):
            return json.dumps(user)

    return '{}'


# Helpers for the Virgool RSC profile scheme (see "Virgool" entry below).
def _virgool_parse_rsc_rows(chunk_text):
    """Split an RSC push payload into ``{chunk_id: parsed_json}``.

    Each row in an RSC push has the shape ``"<hex_id>:<json>\\n"``;
    rows that do not parse as JSON are skipped silently (RSC bookkeeping
    rows like ``10:[[...]]`` whose body is a list, not the profile).
    """
    rows = {}
    for line in chunk_text.split('\n'):
        if ':' not in line:
            continue
        rid, _, body = line.partition(':')
        body = body.strip()
        if not body:
            continue
        try:
            rows[rid.strip()] = json.loads(body)
        except (ValueError, json.JSONDecodeError):
            continue
    return rows


def _virgool_user_row_from_chunk(chunk_text):
    """Find the Virgool profile object inside an RSC push payload.

    Picks the first parsed row that *looks like* the profile object
    (must contain both ``username`` and ``followersCount``), then
    one-level-resolves any ``"$<chunk_id>"`` cross-row references in
    that object's top-level fields (e.g. ``socials``).
    """
    rows = _virgool_parse_rsc_rows(chunk_text)

    user_row = None
    for value in rows.values():
        if (isinstance(value, dict)
                and 'followersCount' in value
                and 'username' in value):
            user_row = value
            break

    if user_row is None:
        raise ValueError('virgool: no SSR user row found in RSC push payload')

    resolved = dict(user_row)
    for key, value in user_row.items():
        if isinstance(value, str) and len(value) > 1 and value.startswith('$'):
            ref = value[1:]
            if ref in rows:
                resolved[key] = rows[ref]
    return resolved


def _virgool_socials_dict(user_row):
    """Normalise ``socials`` to a flat ``{platform: handle}`` dict.

    Two shapes have been observed in the wild:

    * dict form (current SSR shape): ``{"twitter":"00397","linkedin":null}``
    * list form (older docs / API shape): ``[{"type":"twitter","url":"..."}]``

    Anything that is `None`/empty/missing is dropped so callers do not
    have to distinguish "field present but null" from "field absent".
    """
    socials = user_row.get('socials')
    out = {}
    if isinstance(socials, dict):
        for platform, handle in socials.items():
            if handle:
                out[str(platform).lower()] = str(handle)
    elif isinstance(socials, list):
        for item in socials:
            if not isinstance(item, dict):
                continue
            platform = item.get('type') or item.get('platform')
            url = item.get('url') or item.get('handle')
            if platform and url:
                out[str(platform).lower()] = str(url)
    return out


def _virgool_social(user_row, platform):
    return _virgool_socials_dict(user_row).get(platform.lower())


def _virgool_links(user_row):
    canonical = {
        'twitter': 'https://twitter.com/{}',
        'linkedin': 'https://www.linkedin.com/in/{}',
        'instagram': 'https://www.instagram.com/{}',
        'github': 'https://github.com/{}',
        'telegram': 'https://t.me/{}',
    }
    socials = _virgool_socials_dict(user_row)
    links = []
    for platform, handle in socials.items():
        if handle.startswith('http://') or handle.startswith('https://'):
            links.append(handle)
        elif platform in canonical:
            links.append(canonical[platform].format(handle))
        else:
            links.append(handle)
    return links


# Insert this entry inside the `schemes = { ... }` dict, after `Flickr`
# and before `Yandex Disk file`. Same shape as `Flickr` /
# `Yandex Q (Znatoki) user profile`: `extract_json` + `transforms` chain.


def _gh_handle_for(accounts, provider):
    for a in accounts:
        if a.get('provider') == provider:
            url = (a.get('url') or '').split('?')[0].split('#')[0].rstrip('/')
            handle = url.rsplit('/', 1)[-1].lstrip('@') or None
            if provider == 'bluesky' and handle:
                return handle.removesuffix('.bsky.social')
            return handle
    return None


def _bio_site_section(profile, section_type):
    for item in profile.get('body') or []:
        if item.get('type') == section_type:
            return item.get('section') or {}
    return {}


def _bio_site_social_handles(profile):
    return _bio_site_section(profile, 'section_social').get('handles') or []


def _bio_site_links(profile):
    urls = []
    for handle in _bio_site_social_handles(profile):
        if handle.get('url'):
            urls.append(handle.get('url'))

    links_section = _bio_site_section(profile, 'section_links')
    for link in links_section.get('links') or []:
        if link.get('url'):
            urls.append(link.get('url'))
    return urls


def _bio_site_social_value(profile, provider):
    for handle in _bio_site_social_handles(profile):
        if handle.get('type') == provider:
            return handle.get('value')
    return None


def _faceit_current_game(profile):
    games = profile.get('games') or {}
    game_key = profile.get('flag')
    if game_key and isinstance(games.get(game_key), dict):
        return games[game_key]
    for game in games.values():
        if isinstance(game, dict):
            return game
    return {}


def _faceit_streaming_links(profile):
    streaming = profile.get('streaming') or {}
    links = {}
    for platform, handle in streaming.items():
        if handle:
            links[platform.removesuffix('_id')] = handle
    return links


def _vbulletin_id_from_href(href):
    """Return a vBulletin profile id encoded in a profile/search link."""
    parsed = urlparse(href)
    page = parsed.path.rsplit('/', 1)[-1]
    query = parse_qs(parsed.query)
    if page in ('member.php', 'profile.php'):
        return (query.get('u') or [None])[0]
    if page == 'search.php' and (query.get('do') or [None])[0] == 'finduser':
        return (query.get('u') or query.get('userid') or [None])[0]
    return None


def _vbulletin_uid(soup):
    """Extract a profile id without treating thread participants as one profile."""
    relpath = soup.find(string=lambda value: value and 'RELPATH' in value)
    if relpath:
        match = re.search(r'RELPATH\s*=\s*["\']member\.php\?u=(\d+)', relpath)
        if match:
            return match.group(1)

    header = soup.find(id='memberinfoheader') or soup.find(id='avatar')
    if header:
        ids = {
            _vbulletin_id_from_href(a.get('href', ''))
            for a in header.find_all('a', href=True)
        }
        ids.discard(None)
        if len(ids) == 1:
            return ids.pop()

    stats = soup.find(id='stats')
    links = (
        stats.find_all('a', href=True)
        if stats else soup.find_all('a', href=True)
    )
    ids = {_vbulletin_id_from_href(a.get('href', '')) for a in links}
    ids.discard(None)
    return ids.pop() if len(ids) == 1 else None


def _vbulletin_stat_groups(soup):
    """Statistics of a vBulletin member page as groups of value elements.
    vB3 puts each group in a <fieldset class="statistics_group"> of
    <li><span class="shade">label:</span> value</li>; vB4 puts <dl class="stats">
    rows under <h5> group headings in #view-stats. Labels are localised; the
    first group opens with the post count, the "general" group holds the last
    activity (the value carrying a <span class="time">) and the join date."""
    groups = []
    for fieldset in soup.select('fieldset.statistics_group'):
        groups.append(fieldset.find_all('li'))
    stats = soup.find(id='view-stats')
    if stats and not groups:
        for node in stats.find_all(['h5', 'dl']):
            if node.name == 'h5' or not groups:
                groups.append([])
            if node.name == 'dl' and node.find('dd'):
                groups[-1].append(node.find('dd'))
    return [g for g in groups if g]


def _vbulletin_value(node):
    shade = node.find(class_='shade')
    text = node.get_text(' ', strip=True)
    if shade:
        text = text.replace(shade.get_text(' ', strip=True), '', 1)
    return ' '.join(text.split()) or None


def _vbulletin_posts(soup):
    groups = _vbulletin_stat_groups(soup)
    value = _vbulletin_value(groups[0][0]) if groups else None
    return re.sub(r'[^0-9]', '', value) if value and re.fullmatch(r'[\d.,\s\u00a0]+', value) else None


def _vbulletin_dates(soup):
    """(joined, last activity) from the stats group that holds a timed value."""
    for group in _vbulletin_stat_groups(soup)[1:]:
        if not any(node.find(class_='time') for node in group):
            continue
        seen = next((_vbulletin_value(n) for n in group if n.find(class_='time')), None)
        joined = next((_vbulletin_value(n) for n in group if not n.find(class_='time') and not n.find('a')
                       and not re.fullmatch(r'\d+(?:[.,]\d+)?', _vbulletin_value(n) or '0')), None)
        return joined, seen
    last = soup.find(id='last_online')
    return None, _vbulletin_value(last) if last else None


def _vbulletin_title(soup):
    title = soup.select_one('#userinfo .usertitle') or soup.select_one('#username_box h2')
    return title.get_text(' ', strip=True) or None if title else None


def _vbulletin_username(soup):
    member_username = soup.find(class_='member_username')
    if member_username:
        return member_username.get_text(' ', strip=True)

    username_box = soup.find(id='username_box')
    heading = username_box.find('h1') if username_box else None
    if heading:
        # the heading also holds the online-status icon/text ("<name> is offline")
        own = ' '.join(t.strip() for t in heading.find_all(string=True, recursive=False)
                       if t.strip() and type(t).__name__ == 'NavigableString')
        return own or heading.get_text(' ', strip=True)

    # vBulletin 3.0-3.6: <td class="tcat">View Profile<span class="normal">: name</span></td>
    for cell in soup.select('td.tcat span.normal'):
        name = cell.get_text(' ', strip=True).lstrip(':').strip()
        if name:
            return name
    return None


def _yt_redirect_urls(data):
    """Collect external destination URLs from youtube.com/redirect?...q= links in ytInitialData."""
    urls = set()
    for u in re.findall(r'youtube\.com/redirect\?[^"]*?q=([^"&]+)', json.dumps(data)):
        decoded = unquote(u)
        if 'youtube.com' not in decoded and 'google.com' not in decoded:
            urls.add(decoded)
    return list(urls)


def _yt_find_about(data):
    """Depth-first search for the aboutChannelViewModel dict, wherever YouTube nests it."""
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            about = node.get('aboutChannelViewModel')
            if isinstance(about, dict):
                return about
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return {}


def _yt_social_username(data, domain):
    """Extract a username from YouTube redirect URLs for a given social platform domain."""
    for url in data.get('_all_redirect_urls', []):
        if domain in url.lower():
            path = re.sub(r'https?://(www\.|[a-z]{2}\.)?', '', url).split('/')
            if len(path) >= 2 and path[1]:
                username = path[1].rstrip('/')
                if username and username not in ('invite',):
                    return username
            if 'invite' in url and len(path) >= 3:
                return path[2].rstrip('/')
    return None


def _lens_attr(attrs, *keys):
    """Return the first Lens metadata attribute value whose key matches any of `keys`."""
    if not attrs:
        return None
    wanted = {k.lower() for k in keys}
    for a in attrs:
        if isinstance(a, dict) and str(a.get('key', '')).lower() in wanted and a.get('value'):
            return a['value']
    return None

def _extract_teletype_blog(state):
    """Merge a Teletype blog's profile with stats pulled from its article section."""
    blogs = (state.get('blogs') or {}).get('items') or []
    blog = next((b for b in blogs if b.get('uri')), {})

    articles = (state.get('blog_articles') or {}).get('items') or {}
    details = (articles.get(str(blog.get('id') or '')) or {}).get('blog') or {}

    return {
        **blog,
        'posts_count': (details.get('sections') or {}).get('published'),
        'topics': [
            topic.get('uri')
            for topic in (details.get('topics') or [])
            if topic.get('uri')
        ],
    }


def _search_group(pattern, text, group=1):
    """First capture group of `pattern` in `text`, or None when it doesn't match."""
    match = re.search(pattern, text or '')
    return match.group(group) if match else None

def _xenforo_profile(page):
    """Read a XenForo member page, which has no API behind it.

    The forum answers /members/?username=<name> with a redirect to the profile,
    and the profile carries the numeric id in two places. og:url is the one to
    trust: it survives even the login wall many instances put in front of member
    pages, and it is what tells a profile apart from the member listing a failed
    search falls back to — that listing is full of other people's data-user-id
    attributes.

    Labels like "Messages" and "Joined" are localised, so nothing is read by
    them: the counters are reached through the links they wrap, and the two
    dates are the first two <time> elements of the member header, in order.
    Those dates come rendered in the viewer's timezone, so the offset on them
    depends on where the request came from.
    """
    def find(pattern):
        match = re.search(pattern, page)
        return match.group(1) if match else None

    # boards without URL rewriting link index.php?members/<name>.<id>/
    member = re.search(r'og:url"\s+content="[^"]*[/?]members/([^/"]+)\.(\d+)/', page)
    if member:
        uid, username = member.group(2), unquote(member.group(1))
    elif 'memberHeader' in page:
        # a profile that ships no og:url — take the id off the header instead
        uid, username = find(r'data-user-id="(\d+)"'), None
    else:
        return '{}'

    def digits(value):
        return re.sub(r'[^0-9]', '', value) or None if value else None

    # og:url carries the URL slug, which XenForo lower-cases and strips of
    # punctuation; the member header shows the name as the member wrote it
    # The name sits in an <a> or <span> with class "username". Themes wrap it
    # in styling spans, and some add a badge inside the same element (a
    # verified tick); the member title follows in a separate blurb. So skip
    # the opening wrappers and keep only the name's own text.
    shown = re.search(
        r'class="memberHeader-name"[\s\S]*?<(a|span)\b[^>]*class="username[^"]*"[^>]*>([\s\S]*?)</\1>', page)
    if shown:
        inner = re.sub(r'^(?:\s*<(?!/)[^>]+>)+', '', shown.group(2))
        shown = html.unescape(inner.split('<')[0]).strip() or None
    if shown:
        username = shown

    # XenForo 2 renders "Last seen" in <dd dir="auto"> and "Joined" in a plain
    # <dd>, in whichever order the theme puts them; XenForo 1 has neither.
    joined = find(r'<dd>\s*<time[^>]*datetime="([^"]+)"')
    seen = find(r'<dd dir="auto">\s*<time[^>]*datetime="([^"]+)"')
    if not joined and not seen:
        times = re.findall(r'<time[^>]*datetime="([^"]+)"', page)
        joined, seen = (times + [None, None])[:2]
    image = find(r'<img[^>]+src="([^"]*/avatars/[^"]+)"')
    base = find(r'og:url"\s+content="(https?://[^/"]+)')
    if image and image.startswith('/') and not image.startswith('//') and base:
        image = base + image
    return json.dumps({
        'uid': uid,
        'username': username,
        'image': image,
        'created_at': joined,
        'latest_activity_at': seen,
        # counters come out of the page grouped, as "9,193"
        'posts_count': digits(find(r'search/member(?:\?|&amp;|&)user_id=\d+"[^>]*>\s*([\d,.\s]+?)\s*<')),
        'xenforo_points': digits(find(r'/trophies"[^>]*>\s*([\d,.\s]+?)\s*<')),
    })


def _phpbb_search_activity(page, posts):
    """What an author search shows besides the identity, read from markup only.

    Results are newest first, so the first post's date is the latest activity;
    it stays in the board's own language and format. The heading holds the
    total number of hits ("Search found 134 matches", "Die Suche ergab 134
    Treffer"): only its number is read. Forum and topic names come from the
    viewforum/viewtopic links in each post's header, in order of appearance.
    """
    def unique(values):
        return list(dict.fromkeys(v for v in values if v))

    def link_texts(pattern):
        return unique(html.unescape(re.sub(r'<[^>]+>', '', t)).strip()
                      for block in posts for t in re.findall(pattern, block))

    first = posts[0]
    date = (_search_group(r'<dd class="search-result-date">\s*([^<]+?)\s*</dd>', first)
            # older themes put the date in the first plain <dd>
            or _search_group(r'</dt>\s*<dd>\s*([^<]*\d[^<]*?)\s*</dd>', first))
    heading = _search_group(r'<h2 class="searchresults-title">([^<]*)</h2>', page)
    matches = _search_group(r'(\d+(?:[.,\s\u00a0\u202f]\d{3})*)', heading) if heading else None
    return {
        'last_posts_count': len(posts),
        'latest_activity_at': date,
        'posts_count': re.sub(r'\D', '', matches) if matches else None,
        'forums': link_texts(r'<a href="[^"]*viewforum\.php\?[^"]*"[^>]*>([\s\S]*?)</a>'),
        'topics': link_texts(r'<a href="[^"]*viewtopic\.php\?(?:[^"]*?(?:&amp;|&))?t=\d+[^"]*"[^>]*>([\s\S]*?)</a>'),
    }


def _smf_blocks(soup):
    """SMF profile summary: #detailedinfo holds <dl> blocks of localised
    <dt>label</dt><dd>value</dd> pairs, so values are told apart by shape and
    place, never by label. The posts row reads "1,726 (0.3 per day)"; the
    last block ("noborder") starts with the registration date, then the
    member's local time, and ends with the last visit unless they hide it."""
    info = soup.find(id='detailedinfo')
    return [[dd.get_text(' ', strip=True) for dd in dl.find_all('dd', recursive=False)]
            for dl in info.find_all('dl')] if info else []


def _smf_posts(soup):
    for block in _smf_blocks(soup):
        for value in block:
            count = _search_group(r'^([\d][\d.,\s\u00a0]*)\(', value)
            if count:
                return re.sub(r'\D', '', count)
    return None


def _smf_dates(soup):
    info = soup.find(id='detailedinfo')
    last = info.find('dl', class_='noborder') if info else None
    values = [dd.get_text(' ', strip=True) for dd in last.find_all('dd', recursive=False)] if last else []
    values = [v if re.search(r'\d', v) else None for v in values]
    created = values[0] if values else None
    # with the status hidden only the date and local time (and maybe language) remain
    seen = values[-1] if len(values) >= 3 else None
    return created, seen


def _smf_host(soup):
    link = soup.find('a', href=re.compile(r'area=showposts;u=\d+'))
    return urlparse(link['href']).hostname if link else None


def _smf_links(soup):
    """External links in the icon list under the avatar (website, socials)."""
    info, host = soup.find(id='basicinfo'), _smf_host(soup)
    hrefs = [a['href'] for a in info.select('ul a[href^="http"]')] if info else []
    return list(dict.fromkeys(h for h in hrefs if urlparse(h).hostname != host))


def _smf_website(soup):
    """The website icon: SMF 2.1 marks it main_icons www, 2.0 uses www_sm.gif."""
    info = soup.find(id='basicinfo')
    for a in info.select('ul a[href^="http"]') if info else []:
        if a.select_one('.www') or a.select_one('img[src*="www_sm"]'):
            return a['href']
    return None


def _searched_member(page, request_url, name_key, query_param):
    """Member-name autocomplete endpoints (Invision findMember, MyBB get_users)
    list every member whose name starts with (on some boards: contains) the
    query, and the answer does not say what was asked. Only the request URL
    does, so return the member whose name is the query, compared case-blind,
    or nothing: a near match would hand out somebody else's id."""
    try:
        data = json.loads(page)
    except ValueError:
        return '{}'
    wanted = parse_qs(urlparse(request_url or '').query).get(query_param, [None])[0]
    if not wanted or not isinstance(data, list):
        return '{}'
    wanted = html.unescape(wanted).strip().casefold()
    for member in data:
        if not isinstance(member, dict) or not isinstance(member.get(name_key), str):
            continue
        if html.unescape(member[name_key]).strip().casefold() == wanted:
            return json.dumps(member)
    return '{}'


def _flarum_page_user(page):
    """A Flarum page carries its JSON:API document: Flarum 1.x in
    <script id="flarum-json-payload">, older builds inline in app.load({...}).
    Returns the user resource with its group names folded in, or {} when the
    page is not a user profile (a discussion, the index, an error page)."""
    raw = _search_group(r'<script id="flarum-json-payload" type="application/json">([\s\S]*?)</script>', page)
    if raw is None:
        raw = _search_group(r'app\.load\((\{[\s\S]*?\})\);?\s*(?:flarum|app)\.', page)
    try:
        doc = json.loads(raw or '').get('apiDocument') or {}
    except ValueError:
        return {}
    user = doc.get('data')
    if not isinstance(user, dict) or user.get('type') != 'users':
        return {}
    group_ids = {g.get('id') for g in ((user.get('relationships') or {}).get('groups') or {}).get('data') or []}
    groups = [i.get('attributes', {}).get('nameSingular') for i in doc.get('included') or []
              if i.get('type') == 'groups' and i.get('id') in group_ids]
    return {**(user.get('attributes') or {}), 'id': user.get('id'), 'groups': [g for g in groups if g]}


def _phpbb_profile(page):
    """Read what a phpBB board shows about one member, which has no API behind it.

    maigret reaches a member two ways, and both answers carry the numeric id in
    the profile link, memberlist.php?mode=viewprofile&u=<id>: the member list
    filtered by name (memberlist.php?username=<name>) comes back with one row,
    and an author search (search.php?author=<name>) comes back with that
    member's posts, each headed by the same link. The profile page itself
    (memberlist.php?mode=viewprofile&u=<id>) names its owner in the first row
    of its details list and carries the id in the "search user's posts" link.

    One person on the page is what tells an answer about a member apart from a
    listing: a keyword search lists posts by everyone and an unfiltered member
    list is the whole board, so a page with several ids yields nothing rather
    than whoever is on top. The login wall, the flood-control notice and the
    "no matches" notice carry none of the three shapes and yield nothing too.

    Labels like "Posts" and "Joined" are localised, so nothing is read by them:
    the counters sit in the cell and the link that carry them, and the join date
    is the first row of the details list, in the board's own language and
    timezone. The id is read from the link and never from the page text.
    """
    member_link = r'<a href="[^"]*memberlist\.php\?mode=viewprofile(?:&amp;|&)u=(\d+)[^"]*"[^>]*>([^<]+)</a>'

    def digits(value):
        return re.sub(r'[^0-9]', '', value) or None if value else None

    def text(fragment):
        return html.unescape(re.sub(r'<[^>]+>', '', fragment)).strip() or None

    # an author search: every post on the page is headed by the same member.
    # The name is compared across posts rather than the link, because a URL
    # rewriting mod can leave the two forms side by side on one page, and a
    # post whose author has no profile link carries a name but no id.
    posts = re.findall(r'<dl class="postprofile[^"]*">[\s\S]*?</dl>', page)
    if posts:
        names = {text(_search_group(r'<dt class="author">[^<]*<(?:a|span)[^>]*>([^<]+)<', block)) for block in posts}
        uids = {_search_group(member_link, block) for block in posts} - {None}
        if None in names or len(names) != 1 or len(uids) != 1:
            return '{}'
        return json.dumps({'uid': uids.pop(), 'username': names.pop(), **_phpbb_search_activity(page, posts)})

    # the member list filtered by name: exactly one row names a member
    listing = re.search(r'<table[^>]*id="memberlist"[\s\S]*?</table>', page)
    if listing:
        rows = [row for row in re.findall(r'<tr[^>]*>[\s\S]*?</tr>', listing.group(0)) if re.search(member_link, row)]
        if len(rows) != 1:
            return '{}'
        row = rows[0]
        member = re.search(member_link, row)
        return json.dumps({
            'uid': member.group(1),
            'username': member.group(2).strip(),
            'created_at': _search_group(r'<td>\s*([^<]*?)\s*</td>', row),
            # the count is a link to the member's posts when search is enabled
            'posts_count': digits(_search_group(r'<td class="posts">\s*(?:<a[^>]*>)?\s*([\d,.\s]+?)\s*<', row)),
            'website': _search_group(r'<td class="info">[\s\S]*?<a[^>]*href="([^"]+)"', row),
        })

    # the profile page: its owner is the first row of the details list
    # skins comment out rows they hide (KVR Audio keeps <!--<dd>rank</dd>-->)
    # and give the cells classes, so comments go first and any <dd> counts
    details = re.search(r'<dl class="left-box details profile-details">[\s\S]*?<dd\b[^>]*>([\s\S]*?)</dd>',
                        re.sub(r'<!--[\s\S]*?-->', '', page))
    uid = _search_group(r'href="[^"]*search\.php\?author_id=(\d+)', page)
    if uid:
        # the block that holds the search link starts with the join date
        activity = re.search(r'<dl class="details">(?:(?!</dl>)[\s\S])*?author_id=' + uid, page)
    else:
        # boards that keep search from guests drop that link; the page's own
        # canonical URL still names the member, and the join date opens the
        # last details block that has any rows
        uid = _search_group(r'<link rel="canonical" href="[^"]*memberlist\.php\?mode=viewprofile(?:&amp;|&)u=(\d+)"', page)
        blocks = [b for b in re.findall(r'<dl class="details">[\s\S]*?</dl>', page) if '<dd>' in b]
        activity = re.search(r'[\s\S]+', blocks[-1]) if blocks else None
    if not details or not uid:
        return '{}'
    return json.dumps({
        'uid': uid,
        'username': text(details.group(1)),
        'created_at': _search_group(r'<dd>\s*([^<]*?)\s*</dd>', activity.group(0)) if activity else None,
        'posts_count': digits(_search_group(r'<dd>\s*([\d,.\s]+?)\s*(?:\||<)', activity.group(0))) if activity else None,
    })


def _gitea_profile(page):
    """Read a Gitea or Forgejo user page (Forgejo is a Gitea fork with the same profile).

    maigret checks these instances by the profile page itself, {host}/{username},
    so the page is read rather than the /api/v1/users/<name> endpoint. The layout
    differs between versions: Gitea 1.2x puts the name in plain spans inside
    #profile-avatar-card, Forgejo in span.username under .profile-avatar-name.
    Nothing is read by those classes. What every version shares is the
    "?tab=followers" and "?tab=following" links, whose path ends in the username
    and whose text starts with the count, the "Joined on" date as a machine-readable
    attribute (datetime= on <relative-time>, date= on <absolute-date>), and the
    og: tags, where og:title is the full name when the user set one and the
    username otherwise.

    Labels are localised ("Followers", "Abonnenten"), so counts are read as the
    first number in the link text and the date only from the attribute. A page
    without a followers link (an organisation, a login wall) yields nothing.
    An avatar URL on localhost (an instance that never set its ROOT_URL) is dropped.
    """
    followers = re.search(r'<a[^>]*href="[^"]*/([^/"?]+)\?tab=followers"[^>]*>([\s\S]*?)</a>', page)
    if not followers:
        return '{}'
    username = html.unescape(followers.group(1))

    def count(fragment):
        # "1,234 Followers", "1.234 Abonnenten": the first number, separators dropped
        number = _search_group(r'(\d[\d,.\s]*)', re.sub(r'<[^>]+>', '', fragment or ''))
        return re.sub(r'[^0-9]', '', number) if number else None

    def og(prop):
        value = _search_group(r'<meta property="og:' + prop + r'" content="([^"]*)"', page)
        return (html.unescape(value).strip() or None) if value else None

    image = og('image')
    if image and re.match(r'https?://(?:localhost|127\.0\.0\.1|\[::1\])(?:[:/]|$)', image):
        image = None  # an instance whose ROOT_URL was never set links avatars to itself

    following = _search_group(
        r'<a[^>]*href="[^"]*/' + re.escape(followers.group(1)) + r'\?tab=following"[^>]*>([\s\S]*?)</a>', page)
    title = og('title')
    return json.dumps({
        'username': username,
        'fullname': title if title and title != username else None,
        'image': image,
        'created_at': _search_group(
            r'Joined on\s*<(?:relative-time|absolute-date)\b[^>]*?\s(?:datetime|date)="([^"]+)"', page),
        'follower_count': count(followers.group(2)),
        'following_count': count(following),
    })


def _gitea_legacy_profile(page):
    """Read the user page of Gitea 1.21 and older, which has no #profile-avatar-card.

    What 1.8 to 1.21 share is <span class="username text center"> for the username
    and the og: tags. The rest moved between versions and is read where it is found:
    follower counts are links to /<user>/followers up to 1.9 and to ?tab=followers
    later, with the number before the label or in a label after it; the date is
    plain English text ("Joined on Apr 09, 2021") on the oldest versions and a datetime
    attribute on the later ones, RFC 1123 on 1.19 and ISO 8601 on 1.21. Location and website appear from 1.15 on, next to their icons.
    A translated date without the attribute is left out rather than guessed.
    """
    username = _search_group(r'<span class="username text center">\s*([^<\s][^<]*?)\s*</span>', page)
    if not username:
        return '{}'
    username = html.unescape(username)

    def og(prop):
        value = _search_group(r'<meta property="og:' + prop + r'" content="([^"]*)"', page)
        return (html.unescape(value).strip() or None) if value else None

    def count(tab):
        link = _search_group(
            r'<a[^>]*href="[^"]*/' + re.escape(username) + r'(?:\?tab=|/)' + tab + r'"[^>]*>([\s\S]*?)</a>', page)
        number = _search_group(r'(\d[\d,.\s]*)', re.sub(r'<[^>]+>', '', link or ''))
        return re.sub(r'[^0-9]', '', number) if number else None

    def beside(icon, pattern):
        # the <li> that carries the icon; icons are <i> up to 1.12 and <svg> after
        item = _search_group(r'<li>\s*<(?:i|svg)[^>]*octicon-' + icon + r'\b([\s\S]*?)</li>', page)
        return _search_group(pattern, item or '')

    joined = beside('(?:clock|calendar)', r'\s(?:datetime|date)="([^"]+)"')
    if joined and not joined[0].isdigit():
        # 1.19 writes the attribute as RFC 1123: "Tue, 03 Jun 2025 14:26:52 +0300"
        joined = parse_datetime_str(html.unescape(joined)).isoformat()
    if not joined:
        text = beside('(?:clock|calendar)', r'Joined on\s+([A-Z][a-z]{2} \d{1,2}, \d{4})')
        if text:
            joined = parse_datetime_str(text).strftime('%Y-%m-%d')

    image = og('image')
    if image and re.match(r'https?://(?:localhost|127\.0\.0\.1|\[::1\])(?:[:/]|$)', image):
        image = None  # an instance whose ROOT_URL was never set links avatars to itself
    title = og('title')
    location = beside('location', r'<span[^>]*>\s*([^<]+?)\s*</span>') or beside('location', r'>\s*([^<>\s][^<>]*?)\s*$')
    return json.dumps({
        'username': username,
        'fullname': title if title and title != username else None,
        'image': image,
        'created_at': joined,
        'location': html.unescape(location) if location else None,
        'website': beside('link', r'<a[^>]*href="([^"]+)"'),
        'follower_count': count('followers'),
        'following_count': count('following'),
    })


def _bbpress_profile(page):
    """Read what a bbPress forum shows about one member.

    bbPress has no API, and the WordPress REST user route is shut on nearly
    every board that runs it, so the profile page is all there is. Themes
    reskin that page freely, but the paragraphs below come from bbPress core
    and carry classes of their own, so they are found by class and never by
    position or by their labels, which are translated per board.

    Two of them share the class bbp-user-forum-role: core prints the
    registration age in the first and the forum role in the second. A board
    that prints only one of the two breaks that order, so they are told apart
    by content instead -- an age carries digits and a role does not.
    """
    # the block holds the member's link and picture; it ends at that link's
    # close, which bounds it whatever a lazy-loading plugin puts in the img
    avatar = _search_group(r'(<div[^>]*id=["\']bbp-user-avatar["\'][\s\S]*?</a>)', page)

    def text(fragment):
        plain = html.unescape(re.sub(r'<[^>]+>', ' ', fragment or ''))
        return re.sub(r'\s+', ' ', plain).strip() or None

    def paras(cls):
        found = re.findall(r'<p[^>]*class=["\'][^"\']*\b%s\b[^"\']*["\'][^>]*>([\s\S]*?)</p>' % cls, page)
        return [p for p in (text(f) for f in found) if p]

    def tail(value):
        # the labels are translated per board; the value follows the last colon
        return value.split(':')[-1].strip() if value and ':' in value else value

    def count(cls):
        # "Replies Created: 2,001" -- the separator is the board's, not ours
        found = re.findall(r'([\d][\d,.\u00a0\s]*)\s*$', ' '.join(paras(cls)) or '')
        return re.sub(r'\D', '', found[-1]) if found else None

    roles = paras('bbp-user-forum-role')
    ages = [tail(p) for p in roles if re.search(r'\d', p)]
    names = [tail(p) for p in roles if not re.search(r'\d', p)]

    # an @nicename heading is bbPress core, but a theme can put its own text
    # there, and the slug is also in the link the avatar block always carries
    heading = text(_search_group(r'<h2[^>]*entry-title[^>]*>\s*(@[\s\S]*?)</h2>', page))

    # a lazy-loading plugin leaves a placeholder in src and the real file in
    # data-lazy-src, so the first source that is not inlined is the picture
    sources = re.findall(r'(?:data-lazy-)?src=["\']([^"\']+)["\']', avatar or '')
    image = next((s for s in sources if not s.startswith('data:')), None)

    return json.dumps({k: v for k, v in {
        'username': (heading or '').lstrip('@')
                    or _search_group(r'href=["\'][^"\']*/users/([^/"\'?#]+)', avatar),
        'fullname': html.unescape(_search_group(r'title=["\']([^"\']+)["\']', avatar) or '').strip(),
        'image': html.unescape(image) if image else None,
        # core prints an age relative to now; some boards print a date instead
        'created_ago': ages[0] if ages else None,
        'created_at': tail((paras('bbp-user-member-since') or [None])[0]),
        'role': names[0] if names else None,
        'topics_count': count('bbp-user-topic-count'),
        'replies_count': count('bbp-user-reply-count'),
        'bio': (paras('bbp-user-description') or [None])[0],
    }.items() if v})


def _buddypress_profile(page):
    """Read what a BuddyPress member page shows about its owner.

    BuddyPress is a WordPress plugin and themes rebuild its profile header
    freely, so nothing here is read from the header's layout. What survives
    reskinning is the avatar's class, which carries the member's WordPress id,
    and the canonical URL, which carries the slug.

    The id is taken only when the whole page names one member. A directory
    page and an activity wall carry the same avatar markup for everyone listed
    on them, and picking the first of those would report a bystander.
    """
    header = _search_group(r'(<div[^>]*id=["\']item-header[\s\S]{0,4000})', page)

    username = (_search_group(r'rel=["\']canonical["\'][^>]*href=["\'][^"\']*/members/([^/"\'?#]+)', page)
                or _search_group(r'property=["\']og:url["\'][^>]*content=["\'][^"\']*/members/([^/"\'?#]+)', page)
                or _search_group(r'id=["\']item-header-avatar["\'][\s\S]{0,400}?href=["\'][^"\']*/members/([^/"\'?#]+)', page))
    if not username:
        return '{}'

    ids = set(re.findall(r'class=["\'][^"\']*\buser-(\d+)-avatar', page))
    uid = (ids.pop() if len(ids) == 1 else None) \
        or _search_group(r'data-bp-item-id=["\'](\d+)', header or '') \
        or _search_group(r'data-bb-user-id=["\'](\d+)', header or '')

    # the member's display name heads the title, with the board's name after a
    # dash, a pipe or a middle dot, depending on the theme
    title = html.unescape(_search_group(r'<title[^>]*>([\s\S]{0,200}?)</title>', page) or '').strip()
    fullname = (_search_group(r'property=["\']og:title["\'][^>]*content=["\']([^"\']+)', page)
                or re.split(r'\s+[\u2013\u2014\u00b7\u2022|-]\s+', title)[0])

    image = html.unescape(
        _search_group(r'id=["\']item-header-avatar["\'][\s\S]{0,500}?<img[^>]*\ssrc=["\']([^"\']+)', page) or '')

    return json.dumps({k: v for k, v in {
        'uid': uid,
        'username': username,
        'fullname': html.unescape(fullname or '').strip() or None,
        # Gravatar is linked without a scheme on some boards, and half a URL is
        # no use to whoever reads this
        'image': ('https:' + image if image.startswith('//') else image) or None,
        # the one value on the page that is not written in the board's language
        'latest_activity_at': _search_group(r'data-livestamp=["\']([^"\']+)', page),
    }.items() if v})


def _vanilla_profile(page):
    """Read what a Vanilla forum shows about one member.

    Vanilla translates the labels in its About panel but not the class names
    beside them, so every field here is found by class. The dates come out of
    the <time> element's datetime attribute, already in ISO, while the text
    next to it is the board's own wording ("May 16", "July 2023").

    Section-Profile is on the body of a member's page and on nothing else. A
    board that hides profiles behind a login answers the same URL with its
    sign-in page, and without that check the forum's own name in the heading
    would be reported as a member's name.
    """
    if 'Section-Profile' not in page:
        return '{}'

    def text(fragment):
        plain = html.unescape(re.sub(r'<[^>]+>', ' ', fragment or ''))
        return re.sub(r'\s+', ' ', plain).strip() or None

    def field(cls):
        # the label is a <dt> carrying the same class, so only the <dd> is read
        return _search_group(r'<dd[^>]*class=["\'][^"\']*\b%s\b[^"\']*["\'][^>]*>([\s\S]{0,300}?)</dd>' % cls, page)

    def stamp(cls):
        return _search_group(
            r'<dd[^>]*class=["\'][^"\']*\b%s\b[^"\']*["\'][^>]*>[\s\S]{0,200}?<time[^>]*datetime=["\']([^"\']+)' % cls,
            page)

    def digits(cls):
        return re.sub(r'\D', '', text(field(cls)) or '') or None

    username = (text(_search_group(r'itemprop=["\']name["\'][^>]*>([^<]{1,60})', page))
                or text(_search_group(r'<h1[^>]*>([\s\S]{0,60}?)(?:<span|</h1>)', page)))
    if not username:
        return '{}'

    return json.dumps({k: v for k, v in {
        'username': username,
        'image': html.unescape(_search_group(
            r'class=["\'][^"\']*(?:ProfilePhotoLarge|ProfilePhoto|PhotoWrap)[^"\']*["\'][\s\S]{0,300}?<img[^>]*\ssrc=["\']([^"\']+)',
            page) or ''),
        'created_at': stamp('Joined'),
        'latest_activity_at': stamp('LastActive'),
        'visits_count': digits('Visits'),
        'points': digits('Points'),
        'role': text(field('Roles')),
    }.items() if v})


def _paragraph_fullname(blog):
    """Prefer the blog's own name over a displayName that is just the wallet.

    Paragraph fills user.displayName with the raw 0x address when an author has
    set no human name. That address is already reported as wallet_address, so
    repeating it as a fullname says nothing; the blog name ("vitalik.eth") does.
    """
    user = blog.get('user') or {}
    shown = ((user.get('displayName') or {}).get('fullName') or '').strip()
    if shown.lower() == (user.get('wallet_address') or '').strip().lower():
        shown = ''
    return shown or blog.get('name') or None


def _snapchat_profile(page):
    """Read a Snapchat profile from its schema.org block.

    Snapchat moved off the Next.js Pages Router, so the __NEXT_DATA__ blob the
    two previous schemes parsed is gone from the page entirely. What stayed is
    the ld+json ProfilePage, which carries the same identity fields and does not
    depend on the framework underneath. The bio and the preview image are not in
    it and are read from the meta tags, as elsewhere in this file.
    """
    def meta(pattern):
        match = re.search(pattern, page)
        return html.unescape(match.group(1)) if match else None

    for raw in re.findall(
        r'<script[^>]+type="application/ld\+json"[^>]*>([\s\S]*?)</script>', page
    ):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get('@type') != 'ProfilePage':
            continue
        person = data.get('mainEntity') or {}
        identifier = person.get('identifier') or {}
        return json.dumps({
            'username': person.get('alternateName') or identifier.get('value'),
            'fullname': person.get('name'),
            # Snapchat does not serve the meta tags to every client, so these two
            # can come back empty where the ld+json above still parses.
            'bio': (meta(r'<meta[^>]+name="description"[^>]+content="([^"]*)"')
                    or meta(r'<meta[^>]+property="og:description"[^>]+content="([^"]*)"')),
            'url': person.get('url'),
            'image': meta(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"'),
            # ld+json puts the snapcode in `image`; the real preview lives in og:image.
            'snapcode_image': person.get('image'),
        })
    return '{}'


def _discourse_html_profile(page):
    """Pull what a Discourse profile page still carries in its server-rendered HTML.

    Modern Discourse draws the profile on the client — everything lives in the JSON
    at /u/<name>.json, which the url_mutation below fetches. The HTML shell is worth
    parsing anyway: it names the user in the avatar URL and carries the bio in
    og:description, which is all one gets when an instance closes its API. There is
    no user id in it.
    """
    def find(pattern):
        match = re.search(pattern, page)
        return html.unescape(match.group(1)) if match else None

    # Every page of a forum carries the generator tag and other people's avatars,
    # so the profile has to be identified before anything is read off it —
    # otherwise a topic page would report whoever posted in it first.
    # The canonical link keeps the sub-route (/u/<name>/summary), which is how
    # maigret stores these accounts, so the name is read without anchoring the end.
    username = find(r'<link rel="canonical" href="[^"]*/u/([^"/?#]+)')
    if not username and re.search(r'<title>\s*Profile - ', page):
        username = find(r'/user_avatar/[^/"]+/([^/"]+)/')
    if not username:
        return '{}'

    bio = find(r'property="og:description" content="([^"]*)"')
    image = find(r'property="og:image" content="([^"]+)"')
    # The canonical link is on the deny page too, so a username on its own is just
    # the request echoed back — instances that refuse anonymous profiles would
    # otherwise "confirm" every name asked about. Something the account owns has
    # to come with it.
    if not (bio or image):
        return '{}'

    return json.dumps({'username': username, 'bio': bio, 'image': image})


def _fl_ld(soup, *keys):
    """Extract a nested value from FL.ru JSON-LD (application/ld+json)."""
    tag = soup.find('script', type='application/ld+json')
    if not tag or not tag.string:
        return None
    try:
        data = json.loads(tag.string)
    except (json.JSONDecodeError, ValueError):
        return None
    for k in keys:
        if isinstance(data, dict):
            data = data.get(k)
        else:
            return None
    return data or None

def _meta(soup, prop, attr='content', tag_attr='property'):
    """Return value from <meta {tag_attr}="{prop}" {attr}="..."/> or None."""
    tag = soup.find('meta', {tag_attr: prop})
    if not tag:
        return None
    return tag.get(attr)

def _meta_re(soup, prop, pattern, group=1, tag_attr='property'):
    """Apply regex pattern to a meta tag's content; return capture group or None."""
    val = _meta(soup, prop, tag_attr=tag_attr)
    if not val:
        return None
    m = re.search(pattern, val)
    return m.group(group) if m else None

def _wikidot_field(soup, label):
    """Wikidot profile-box has <dl><dt>label:</dt><dd>value</dd></dl>.
    Find the <dt> matching the label and return the next <dd> text."""
    box = soup.find(class_='profile-box')
    if not box:
        return None
    for dt in box.find_all('dt'):
        if dt.get_text(strip=True).rstrip(':') == label:
            dd = dt.find_next_sibling('dd')
            if dd:
                return dd.get_text(' ', strip=True) or None
    return None

_NL_MONTHS = {
    'januari': 1, 'februari': 2, 'maart': 3, 'april': 4, 'mei': 5, 'juni': 6,
    'juli': 7, 'augustus': 8, 'september': 9, 'oktober': 10, 'november': 11, 'december': 12,
}


def _nl_date(text):
    """'11 juni 1999' -> '1999-06-11'; '10 december 2026 20:06' -> '2026-12-10 20:06'."""
    m = re.search(r'(\d{1,2}) ([a-z]+) (\d{4})(?: (\d{1,2}:\d{2}))?', text or '')
    if not m or m.group(2) not in _NL_MONTHS:
        return None
    date = '%s-%02d-%02d' % (m.group(3), _NL_MONTHS[m.group(2)], int(m.group(1)))
    return f'{date} {m.group(4)}' if m.group(4) else date


def _tweakers_cell(soup, label):
    """Tweakers gallery tables are rows of <td class="title">label</td><td>value</td>."""
    for td in soup.select('table.galleryInnerTable td.title'):
        if td.get_text(strip=True) == label:
            return td.find_next_sibling('td')
    return None


def _tweakers_text(soup, label):
    cell = _tweakers_cell(soup, label)
    return cell.get_text(' ', strip=True) or None if cell else None


def _tweakers_count(soup, label):
    """Stat cells read '<span class="ranking">#817</span> 2.585 (0,32 per dag)':
    skip the ranking and drop the Dutch thousands separators."""
    cell = _tweakers_cell(soup, label)
    if not cell:
        return None
    text = ' '.join(s for s in cell.find_all(string=True)
                    if not s.find_parent('span', class_='ranking'))
    m = re.search(r'\d[\d.]*', text)
    return m.group(0).replace('.', '') if m else None


def _tweakers_registered(soup, index):
    """'Geregistreerd op 11 juni 1999, laatste wijziging 5 februari 2025.'"""
    text = soup.select_one('.memberInfo p.registered').get_text(' ', strip=True)
    parts = [p for p in text.split(',') if _nl_date(p)]
    return _nl_date(parts[index]) if len(parts) > index else None


def _sc_value(soup, label, strip=None):
    """Star Citizen profile field lookup: find <p class="entry"> with given
    <span class="label">label</span> and return its <strong class="value">."""
    for entry in soup.select('p.entry'):
        label_tag = entry.find('span', class_='label')
        if label_tag and label_tag.get_text(strip=True) == label:
            value_tag = entry.find('strong', class_='value')
            if value_tag:
                text = ' '.join(value_tag.get_text(' ', strip=True).split())
                if strip:
                    text = text.lstrip(strip)
                return text or None
    return None

_PATREON_RSC_CHUNK_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')


def _patreon_rsc_deref(rsc, obj):
    """Resolve `"$<row>"` placeholders to the RSC text rows they point at.

    Long strings (a campaign summary, say) are not inlined — the object holds a
    reference like `"$5f"` and that row carries the text. Row ids are hex, so a
    decimal-only pattern silently leaves anything past row 9 unresolved. Only
    text rows (`T`) are resolved; the payload length in their header is counted
    in UTF-8 bytes, not characters.
    """
    raw = rsc.encode('utf-8')

    def resolve(match):
        row = re.search(rb'(?:^|\n)' + match.group(1).encode() + rb':T([0-9a-f]+),', raw)
        if not row:
            return match.group(0)
        length = int(row.group(1), 16)
        return json.dumps(raw[row.end():row.end() + length].decode('utf-8', 'replace'))

    return re.sub(r'"\$([0-9a-f]+)"', resolve, obj)


def _patreon_rsc_bootstrap(page):
    """Pull the `pageBootstrap` object out of a Patreon App Router page.

    Those profiles carry no __NEXT_DATA__ — the same payload arrives as escaped
    JSON inside `self.__next_f.push([1,"..."])` chunks, so the chunks are decoded,
    joined, and the object is cut out by brace matching. Returns a JSON string
    for the extract_json pipeline, '{}' when the marker is absent.
    """
    rsc = ''.join(json.loads(c) for c in _PATREON_RSC_CHUNK_RE.findall(page))
    marker = rsc.find('"pageBootstrap":')
    if marker < 0:
        return '{}'
    start = rsc.find('{', marker + len('"pageBootstrap":'))
    depth, in_string, escaped = 0, False, False
    for i in range(start, len(rsc)):
        char = rsc[i]
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0:
                return _patreon_rsc_deref(rsc, rsc[start:i + 1])
    return '{}'


def _patreon_user(bootstrap):
    """The `user` entry of a campaign's `included` list — its position varies."""
    return next((i for i in bootstrap['campaign']['included'] if i.get('type') == 'user'), {})


# Shared by both Patreon schemes below: the campaign payload has the same shape
# whether it comes from __NEXT_DATA__ or from the App Router RSC stream.
_PATREON_FIELDS = {
    'patreon_id': lambda x: _patreon_user(x)['id'],
    'patreon_username': lambda x: _patreon_user(x)['attributes']['vanity'],
    'fullname': lambda x: _patreon_user(x)['attributes']['full_name'],
    'links': lambda x: [y['attributes'].get('external_profile_url') for y in x['campaign']['included'] if
                        y['attributes'].get('app_name')],
    'image': lambda x: x['campaign']['data']['attributes']['avatar_photo_url'],
    'image_bg': lambda x: x['campaign']['data']['attributes']['cover_photo_url'],
    'is_nsfw': lambda x: x['campaign']['data']['attributes']['is_nsfw'],
    'created_at': lambda x: x['campaign']['data']['attributes']['published_at'],
    'bio': lambda x: x['campaign']['data']['attributes']['summary'],
}


def _discuz_space(page):
    """Read a Discuz! member space (home.php?mod=space&username=<name>). Labels
    are in the board's language (mostly Chinese), so values are found by
    markup: the member's id is on the send-PM / add-friend links (the markers
    maigret's engine checks), the counters are links to the member's friends,
    replies and threads, and the dates are the YYYY-M-D values of the
    activity list (#pbbs: registered, last visit, ...), in template order.
    A page whose links name several members is not one member's space."""
    uids = set(re.findall(r'id="a_(?:sendpm|friend_li)_(\d+)"', page))
    uids |= set(re.findall(r'\(UID: (\d+)\)', page))
    if len(uids) != 1:
        return {}
    uid = uids.pop()

    def text(fragment):
        return html.unescape(re.sub(r'<[^>]+>', '', fragment or '')).strip() or None

    def count(kind):
        link = _search_group(r'mod=space&(?:amp;)?uid=' + uid + r'&(?:amp;)?do=' + kind + r'[^"]*"[^>]*>([^<]*)</a>', page)
        return _search_group(r'(\d+)\s*$', link.strip()) if link else None

    username = (text(_search_group(r'<h2 class="mbn">\s*([^<]+?)\s*<span class="xw0">\(UID', page))
                or text(_search_group(r'<h2 class="mt">([\s\S]*?)</h2>', page))
                or text(_search_group(r'id="profile_content"[\s\S]*?<h2[^>]*>([\s\S]*?)</h2>', page)))
    # UCenter serves avatar.php?uid=<id>; some boards link the stored file instead
    avatar = _search_group(r'<img src="([^"]*(?:avatar\.php\?uid=' + uid + r'&[^"]*|/avatar/[^"]+))"', page)
    activity = _search_group(r'<ul id="pbbs"[^>]*>([\s\S]*?)</ul>', page) or ''
    dates = re.findall(r'</em>\s*(\d{4}-\d{1,2}-\d{1,2}(?: \d{1,2}:\d{2})?)', activity)
    groups = [text(g) for g in re.findall(r'ac=usergroup&(?:amp;)?gid=\d+"[^>]*>([\s\S]*?)</a>', page)]
    return {
        'uid': uid,
        'username': username,
        'image': avatar if avatar and 'noavatar' not in avatar else None,
        'friends_count': count(r'friend'),
        'replies_count': count(r'thread&(?:amp;)?view=me&(?:amp;)?type=reply'),
        'topics_count': count(r'thread&(?:amp;)?view=me&(?:amp;)?type=thread'),
        'groups': list(dict.fromkeys(g for g in groups if g)),
        'created_at': dates[0] if dates else None,
        'latest_activity_at': dates[1] if len(dates) > 1 else None,
    }


def _phpbb_subsilver_member(page):
    """phpBB 3 member list in the subsilver2 theme (and themes built on it),
    filtered by name: rows are <tr class="row1|row2"> with fixed columns
    #, username, joined, posts, rank (image), PM, e-mail, website. Exactly one
    row naming a member is the member asked for; anything else yields nothing."""
    member_link = r'<a href="[^"]*memberlist\.php\?mode=viewprofile(?:&amp;|&)u=(\d+)[^"]*"[^>]*>([^<]+)</a>'
    # the column headers sort the member list (sk=c: by join date); a search
    # result page also has row1/row2 rows, with other columns
    if not re.search(r'memberlist\.php\?[^"]*sk=c', page):
        return {}
    rows = [r for r in re.findall(r'<tr class="row[12]">([\s\S]*?)</tr>', page) if re.search(member_link, r)]
    if len(rows) != 1:
        return {}
    cells = re.findall(r'<td[^>]*>([\s\S]*?)</td>', rows[0])
    if len(cells) < 5:
        return {}
    member = re.search(member_link, cells[1])
    if not member:
        return {}

    def text(fragment):
        return ' '.join(html.unescape(re.sub(r'<[^>]+>', '', fragment)).split()) or None

    posts = text(cells[3])
    return {
        'uid': member.group(1),
        'username': html.unescape(member.group(2)).strip(),
        'created_at': text(cells[2]),
        'posts_count': re.sub(r'\D', '', posts) if posts and re.fullmatch(r'[\d.,\s]+', posts) else None,
        'role': _search_group(r'<img[^>]*\balt="([^"]+)"', cells[4]) or text(cells[4]),
        'website': _search_group(r'<a href="(https?://[^"]+)"', cells[-1]),
    }


def _nl_datetime(text):
    """'14 augustus 2016 09:01' -> '2016-08-14 09:01' (time part optional)."""
    m = re.search(r'(\d{1,2}) ([a-z]+) (\d{4})(?: (\d{1,2}:\d{2}))?', text or '')
    if not m or m.group(2) not in _NL_MONTHS:
        return None
    date = '%s-%02d-%02d' % (m.group(3), _NL_MONTHS[m.group(2)], int(m.group(1)))
    return date + (' ' + m.group(4) if m.group(4) else '')


def _partyflock_user(page):
    def row(label):
        m = re.search(r'<td class="field">%s</td><td>(.*?)</td>' % label, page, re.S)
        return re.sub(r'<[^>]+>', '', m.group(1)).strip() if m else None

    name = re.search(r'<h1 itemprop="name"[^>]*><a rel="me" href="/user/(\d+):[^"]*">([^<]+)</a>', page)
    if not name:
        return {}
    city = re.search(r'itemprop="addressLocality">\s*<a[^>]*>([^<]+)</a>', page)
    region = re.search(r'itemprop="addressRegion">\s*<a[^>]*>([^<]+)</a>', page)
    country = re.search(r'itemprop="addressCountry">\s*<a[^>]*>([^<]+)</a>', page)
    events = re.search(r'/archive#archive">(\d+)</a>\s*</td>\s*<td[^>]*>&middot;</td>\s*<td>\s*<a[^>]*>evenementen bezocht', page)
    return {
        'uid': name.group(1),
        'username': html.unescape(name.group(2)),
        'city': city and html.unescape(city.group(1)),
        'location': ', '.join(html.unescape(x.group(1)) for x in (city, region) if x) or None,
        'country': country and html.unescape(country.group(1)),
        'gender': row('Geslacht'),
        'created_at': _nl_datetime(row('Lid sinds')),
        'status': row('Status'),
        'latest_activity_at': _nl_datetime(row('Laatst hier')),
        'partyflock_events_count': events and events.group(1),
    }


def _newsifier_user(page):
    person = None
    for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if isinstance(data, dict) and 'ProfilePage' in (data.get('@type') or []):
            person = data.get('mainEntity') or {}
    if not person:
        return {}
    image = person.get('image')
    out = {
        'username': person.get('name'),
        'image': image.get('url') if isinstance(image, dict) else image,
        'links': [person['url']] if person.get('url') else None,
    }
    # The member's latest comments come embedded in the Next.js payload, each
    # carrying the author's numeric id and the likes the member has received.
    name = re.escape(json.dumps(person.get('name', ''))[1:-1])
    comment = re.search(r'\\"username\\":\\"%s\\",\\"user_id\\":(\d+),\\"user_likes\\":(\d+)' % name, page)
    if comment:
        out['uid'] = comment.group(1)
        out['likes_count'] = comment.group(2)
        latest = re.search(r'\\"created_at\\":\\"([0-9T:.\-]+Z)\\"', page[comment.start():])
        if latest:
            out['latest_activity_at'] = latest.group(1)
    return out


def _pixelfed_profile(page):
    """Read a Pixelfed profile page; the counts and names sit in its og tags."""
    title = re.search(r'property="og:title" content="([^"]+?) \(@([^)@"]+)(?:@[^)"]+)?\)"', page)
    if not title:
        return {}
    desc = re.search(r'property="og:description" content="([^"]*)"', page)
    desc = html.unescape(desc.group(1)) if desc else ''
    counts = re.match(r'([\d,.]+) Posts, ([\d,.]+) Following, ([\d,.]+) Followers(?: · ([\s\S]*))?', desc)
    image = _search_group(r'property="og:image" content="([^"]+)"', page)
    # older versions name the id outright; newer ones keep it only in the
    # avatar path, which splits the id into groups of digits
    uid = _search_group(r'<profile[^>]*profile-id="(\d+)"', page)
    if not uid and image:
        path = _search_group(r'/storage/avatars/((?:\d+/)+)', image)
        uid = re.sub(r'\D', '', path).lstrip('0') or None if path else None
    if image and '/avatars/default' in image:
        image = None
    number = lambda v: re.sub(r'\D', '', v) if v else None
    return {
        'uid': uid,
        'username': title.group(2),
        'fullname': html.unescape(title.group(1)),
        'image': image,
        'bio': counts.group(4).strip() or None if counts and counts.group(4) else None,
        'posts_count': number(counts.group(1)) if counts else None,
        'following_count': number(counts.group(2)) if counts else None,
        'follower_count': number(counts.group(3)) if counts else None,
    }


def _escapetalk_profile(page):
    name = _search_group(r'<div class="title">\s*<h1>([^<]+)</h1>', page)
    if not name:
        return {}
    date = re.search(r'<h3>Lid sinds</h3>\s*<p>(\d{2})-(\d{2})-(\d{4})</p>', page)
    return {
        'username': html.unescape(name).strip(),
        'created_at': '%s-%s-%s' % (date.group(3), date.group(2), date.group(1)) if date else None,
        'escapetalk_rooms_count': _search_group(r'</i>\s*(\d+)\s+kamers gespeeld', page),
        'reviews_count': _search_group(r'fa-comment"></i>\s*(\d+)\s+reviews', page),
    }


def _frfans_profile(page):
    name = _search_group(r'<h1 class="header lh-1">\s*([^<]+?)\s*</h1>', page)
    if not name:
        return {}
    # No last-online date: the datetime next to "Laatst online" is the same
    # hardcoded 2018-10-28 for everyone; only the relative text is real.
    joined = _search_group(r'Lid sinds\s*</span>[\s\S]{0,200}?<time[^>]*datetime="([^"]+)"', page)
    return {
        'username': html.unescape(name),
        'created_at': _nl_datetime(joined) or joined,
    }


def _bierista_profile(page):
    head = re.search(r'<h1>([^<]+?)\s*<small>([^<]*)</small></h1>\s*<strong>[^<]*</strong>([\s\S]{0,300}?)</div>', page)
    slug = _search_group(r'<link rel="canonical" href="https://bierista\.nl/profiles/([^"]+)"', page)
    if not head or not slug:
        return {}
    stats = head.group(3)
    return {
        'username': slug,
        'fullname': html.unescape(head.group(1)),
        'location': html.unescape(head.group(2)).strip() or None,
        'badge_count': _search_group(r'<span>(\d+) Badges?</span>', stats),
        'bierista_coins': _search_group(r'<span>(\d+) Biercoins</span>', stats),
        'reviews_count': _search_group(r'<span>(\d+) Reviews?</span>', stats),
    }


def _pepper_user(page):
    start = page.find('window.__INITIAL_STATE__ = ')
    if start < 0:
        return {}
    try:
        state, _ = json.JSONDecoder().raw_decode(page[start + len('window.__INITIAL_STATE__ = '):])
    except ValueError:
        return {}
    user = state.get('user') if isinstance(state, dict) else None
    if not isinstance(user, dict) or not user.get('userId'):
        return {}
    stats = user.get('userStats') or {}
    avatar = user.get('avatar') or {}
    image = None
    if avatar.get('path') and avatar.get('name'):
        image = 'https://static.pepper.com/%s/%s/re/300x300/qt/60/%s.%s' % (
            avatar['path'], avatar['name'], avatar['name'], avatar.get('ext', 'jpg'))
    return {
        'uid': str(user['userId']),
        'username': user.get('username'),
        'image': image,
        'role': user.get('title'),
        'created_at': parse_datetime(user.get('createdAt')),
        'is_private': user.get('isUserProfileHidden'),
        'pepper_deals_count': stats.get('activeDealsCount'),
        'comments_count': stats.get('commentCount'),
        'likes_count': stats.get('likeCount'),
        'follower_count': stats.get('followerCount'),
        'badge_count': stats.get('badgeCount'),
    }


def _instagram_profile(page):
    """The profile Instagram's logged-out profile page preloads for its Relay
    store: a <script type="application/json"> whose query result holds
    xig_user_by_username. The page also preloads the timeline under the same
    key, so the record with a username is the one. Its "id" is another
    internal id; the user id the old page and API gave is "pk". The exact
    post count is only in og:description ("5,063 Posts", English only)."""
    def find(node):
        if isinstance(node, dict):
            user = node.get('xig_user_by_username')
            if isinstance(user, dict) and user.get('username'):
                return user
            node = list(node.values())
        if isinstance(node, list):
            for item in node:
                found = find(item)
                if found:
                    return found
        return None

    for raw in re.findall(r'<script type="application/json"[^>]*>([\s\S]*?)</script>', page):
        if '"xig_user_by_username"' not in raw:
            continue
        try:
            user = find(json.loads(raw))
        except ValueError:
            continue
        if user:
            posts = _search_group(r'<meta property="og:description" content="[^"]*?([\d,]+) Posts', page)
            user = dict(user)
            user['_post_count'] = posts.replace(',', '') if posts else None
            return user
    return {}


def _strip_tags(fragment):
    """Visible text of an HTML fragment, whitespace collapsed; None when empty."""
    if fragment is None:
        return None
    text = re.sub(r'<br\s*/?>', '\n', fragment)
    text = html.unescape(re.sub(r'<[^>]+>', '', text))
    lines = [' '.join(line.split()) for line in text.split('\n')]
    return '\n'.join(line for line in lines if line).strip() or None


def _digits(text):
    """'1,604' -> '1604'; None when there is no number."""
    digits = re.sub(r'\D', '', text or '')
    return digits or None


def _discogs_user(page):
    """Read a Discogs user page (/user/<name>).

    maigret checks the HTML page, which is what this reads; the API scheme above
    only sees api.discogs.com, which maigret fetches with --enrich and which
    Discogs often refuses. Counters are keyed by the link they sit in, not by
    their label, so a translated page reads the same.
    """
    header = _search_group(r'(<div id="user_header"[\s\S]*?</section>)', page)
    if not header:
        return {}
    username = _search_group(r'data-username="([^"]+)"', header)
    if not username:
        return {}

    def count(href_pattern):
        return _digits(_search_group(
            r'<a href="[^"]*' + href_pattern + r'[^"]*"[^>]*>[^<]*<small class="facet_count[^"]*">([^<]+)</small>',
            header))

    bio_items = re.findall(r'<li>([\s\S]*?)</li>', _search_group(
        r'<ul class="list_no_style profile_bio">([\s\S]*?)</ul>', page) or '')
    created_at = location = website = None
    for item in bio_items:
        text = _strip_tags(item)
        link = _search_group(r'<a [^>]*href="(https?://[^"]+)"', item)
        if link:
            website = link
        elif text and text.startswith('Joined on '):
            created_at = text[len('Joined on '):]
        elif text and not location:
            location = text

    return {
        'username': html.unescape(username),
        'fullname': _search_group(r'<span class="real_name" title="([^"]*)"', header),
        'is_employee': 'text_label_staff' in header,
        'image': _search_group(r'class="user_avatar[^"]*"\s+data-large-avatar="([^"]+)"', header),
        'image_bg': _search_group(r"#user_header \{\s*background-image: url\('([^']+)'\)", page),
        'location': location,
        'created_at': created_at,
        'website': website,
        'bio': _strip_tags(_search_group(r'<div class="user_content[^"]*">([\s\S]*?)</div>', page)),
        'discogs_contributions_count': count(r'/contributions\?user='),
        'discogs_collection_count': count(r'/collection'),
        'discogs_wantlist_count': count(r'/wantlist\?user='),
        'discogs_images_count': count(r'/images'),
        'discogs_lists_count': count(r'/lists'),
    }


def _bandcamp_fan(blob):
    """A Bandcamp fan page (bandcamp.com/<name>) carries the whole profile in the
    HTML-escaped data-blob of #pagedata; artist pages live on their own
    subdomains and have no fan_data."""
    data = json.loads(html.unescape(blob))
    fan = data.get('fan_data') or {}
    if not fan.get('fan_id'):
        return {}
    photo = (fan.get('photo') or {}).get('image_id')
    return {
        'uid': fan.get('fan_id'),
        'username': fan.get('username'),
        'fullname': fan.get('name'),
        'bio': fan.get('bio'),
        'location': fan.get('location'),
        'website': fan.get('website_url'),
        'image': 'https://f4.bcbits.com/img/%010d_10.jpg' % photo if photo else None,
        'follower_count': fan.get('followers_count'),
        'following_count': fan.get('following_fans_count'),
        'bandcamp_following_artists_count': fan.get('following_bands_count'),
        'bandcamp_collection_count': data.get('collection_count'),
        'bandcamp_wishlist_count': data.get('wishlist_count'),
        'interests': fan.get('fav_genre'),
    }


def _osm_user(page):
    """Read an OpenStreetMap user page (/user/<display name>).

    The numeric id is only in the id of the heatmap frame; the counters are keyed
    by the sub-page they link to, so the page reads the same in any language
    (the dates in the <dl> are localised, and are taken as printed).
    """
    heading = _search_group(r'(<div class="content-heading[\s\S]*?<div class="content-body">)', page)
    if not heading:
        return {}
    username = _search_group(r'<h1>\s*([^<]+?)\s*<', heading)
    if not username:
        return {}

    def count(sub):
        return _digits(_search_group(
            r'<a href="[^"]*/' + sub + r'">[^<]*</a>\s*<span class="badge count-number">([^<]+)</span>', heading))

    dates = re.findall(r'<dd class="list-inline-item">\s*([^<]+?)\s*</dd>', heading)
    image = _search_group(r'<img class="user_image[^"]*"[^>]*src="([^"]+)"', heading)
    body = _search_group(r'<div class="content-body">([\s\S]*?)<turbo-frame', page) or ''
    return {
        'uid': _search_group(r'id="user_(\d+)_heatmap"', page),
        'username': html.unescape(username),
        'role': _search_group(r'<i class="[^"]*\brole-(\w+)"', heading),
        'image': None if not image or image.startswith('/assets/') else image,
        'bio': _strip_tags(_search_group(r'<div class="richtext text-break">([\s\S]*?)</div>', body)),
        'links': re.findall(r'<a class="icon-link[^"]*"[^>]*href="(https?://[^"]+)"', body) or None,
        'created_at': dates[0] if dates else None,
        # someone who never edited has "No activity yet" there, not a date
        'latest_activity_at': dates[1] if len(dates) > 1 and re.search(r'\d', dates[1]) else None,
        'edit_count': count('history'),
        'osm_notes_count': count('notes'),
        'osm_traces_count': count('traces'),
        'posts_count': count('diary'),
        'comments_count': count('diary_comments'),
    }


def _pexels_user(next_data):
    attrs = (safe_deep_get(json.loads(next_data), 'props', 'pageProps', 'user', 'attributes') or {})
    if not attrs.get('username'):
        return {}
    links = [attrs.get(k) for k in ('youtube', 'tiktok') if attrs.get(k)]
    return {
        'uid': attrs.get('id'),
        'username': attrs.get('username'),
        'fullname': ' '.join(p for p in (attrs.get('first_name'), attrs.get('last_name')) if p) or None,
        'bio': attrs.get('bio'),
        'location': attrs.get('location'),
        'website': attrs.get('website'),
        'instagram_username': attrs.get('instagram'),
        'twitter_username': attrs.get('twitter'),
        'links': links or None,
        'image': (attrs.get('avatar') or {}).get('medium'),
        'is_employee': attrs.get('staff'),
        'follower_count': attrs.get('followers_count'),
        'following_count': attrs.get('followings_count'),
        'photos_count': attrs.get('photos_count'),
        'posts_count': attrs.get('media_count'),
        'views_count': attrs.get('image_views_all_time'),
    }


def _kickstarter_profile(page):
    """Kickstarter's profile page (/profile/<slug or id>): the name is in a
    kickstarter: meta tag, the rest in the server-rendered header."""
    name = _search_group(r'<meta property="kickstarter:name" content="([^"]*)"', page)
    slug = _search_group(r'<meta property="og:url" content="https://www\.kickstarter\.com/profile/([^"/?#]+)"', page)
    if not (name or slug):
        return {}
    badges = _search_group(r'data-badges="([^"]*)"', page)
    try:
        badges = json.loads(html.unescape(badges)) if badges else None
    except ValueError:
        badges = None
    # a badge is an object on some profiles and a bare slug on others
    # (["repeat-creator"])
    badges = [b if isinstance(b, str) else b.get('name') or b.get('title') if isinstance(b, dict) else None
              for b in badges] if isinstance(badges, list) else None
    return {
        'username': slug,
        'fullname': html.unescape(name) if name else None,
        # class="center" on most profiles, "center creator" on a creator's
        'image': _search_group(r'<div [^>]*id="profile_avatar"[^>]*>\s*<img [^>]*src="([^"]+)"', page),
        'kickstarter_backed_count': _digits(_search_group(r'<span class="backed">([^<]+)</span>', page)),
        'badges_list': [b for b in badges if b] or None if badges else None,
    }


def _ld_person(page):
    """The schema.org Person a profile page describes, from its ld+json.

    Sites wrap it three ways: as the block itself, as the mainEntity of a
    ProfilePage, or inside an @graph. The ProfilePage's own dates are kept
    under _created/_modified, since they belong to the account, not the person.
    """
    for raw in re.findall(r'<script[^>]+type="application/ld\+json"[^>]*>([\s\S]*?)</script>', page):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        nodes = data.get('@graph') if isinstance(data, dict) and '@graph' in data else [data]
        for node in nodes if isinstance(nodes, list) else []:
            if not isinstance(node, dict):
                continue
            if node.get('@type') == 'ProfilePage' and isinstance(node.get('mainEntity'), dict):
                person = dict(node['mainEntity'])
                person['_created'] = node.get('dateCreated')
                person['_modified'] = node.get('dateModified')
                return person
            if node.get('@type') == 'Person':
                return dict(node)
    return {}


def _ld_image(person):
    image = person.get('image')
    return image.get('url') if isinstance(image, dict) else image


def _ld_counts(person):
    """{interaction name or type: count} from (agent)interactionStatistic."""
    stats = person.get('interactionStatistic') or person.get('agentInteractionStatistic') or []
    if isinstance(stats, dict):
        stats = [stats]
    counts = {}
    for stat in stats:
        if isinstance(stat, dict):
            key = stat.get('name') or (stat.get('interactionType') or '').rsplit('/', 1)[-1]
            counts[key] = stat.get('userInteractionCount')
    return counts


def _ld_same_as(person):
    same_as = person.get('sameAs') or []
    return [same_as] if isinstance(same_as, str) else same_as


def _handle_from(links, host):
    """The account name out of the first link to `host` in `links`."""
    for link in links or []:
        match = re.match(r'https?://(?:www\.)?' + re.escape(host) + r'/@?([^/?#]+)/?$', link or '')
        if match:
            return match.group(1)
    return None


def _digitalocean_profile(page):
    person = _ld_person(page)
    if not person.get('identifier'):
        return {}
    counts = _ld_counts(person)
    links = _ld_same_as(person)
    return {
        'username': person.get('identifier'),
        'fullname': person.get('name'),
        'bio': person.get('description'),
        'image': _ld_image(person),
        'links': links or None,
        'created_at': person.get('_created'),
        'updated_at': person.get('_modified'),
        'posts_count': counts.get('Tutorials written'),
        'digitalocean_questions_count': counts.get('Questions asked'),
        'answers_count': counts.get('Questions answered'),
        'comments_count': counts.get('Comments made'),
    }


def _figma_profile(page):
    person = _ld_person(page)
    if not person.get('alternateName'):
        return {}
    links = _ld_same_as(person)
    return {
        # the profile's own share image; other profiles linked from the page do not set og:image
        'uid': _search_group(
            r'property="og:image" content="[^"]*?figma\.com(?:&#47;|/)community(?:&#47;|/)profile(?:&#47;|/)(\d+)', page),
        'username': person.get('alternateName'),
        'fullname': person.get('name'),
        'bio': person.get('description'),
        'image': _ld_image(person),
        'links': links or None,
        'is_organization': person.get('@type') == 'Organization',
    }


def _dev_to_profile(page):
    person = _ld_person(page)
    url = person.get('url') or ''
    username = _search_group(r'^https://dev\.to/([^/?#]+)$', url)
    if not username:
        return {}
    links = _ld_same_as(person)
    meta = _search_group(r'<div class="profile-header__meta">([\s\S]*?)</div>', page) or ''
    image = _ld_image(person)
    return {
        'uid': _search_group(r'profile_image(?:/|%2F)(\d+)(?:/|%2F)', image or ''),
        'username': username,
        'fullname': (person.get('name') or '').strip() or None,
        'bio': person.get('description'),
        'image': image,
        'location': _strip_tags(_search_group(r'Location</title>[\s\S]*?</svg>\s*<span>([\s\S]*?)</span>', meta)),
        'created_at': _search_group(r'Joined</title>[\s\S]*?<time datetime="([^"]+)"', meta),
        'twitter_username': _handle_from(links, 'twitter.com') or _handle_from(links, 'x.com'),
        'github_username': _handle_from(links, 'github.com'),
        'links': links or None,
    }


def _strava_athlete(next_data):
    athlete = safe_deep_get(json.loads(next_data), 'props', 'pageProps', 'athlete') or {}
    if not athlete.get('id'):
        return {}
    location = athlete.get('location') or {}
    return {
        'uid': athlete.get('id'),
        'fullname': ' '.join(p for p in (athlete.get('firstName'), athlete.get('lastName')) if p) or None,
        'image': None if athlete.get('hasDefaultProfileImage') else athlete.get('profileImageUrl'),
        'location': ', '.join(location[k] for k in ('city', 'state', 'country') if location.get(k)) or None,
        'country': location.get('country'),
        'city': location.get('city'),
        'strava_subscription': (athlete.get('badge') or {}).get('badgeType'),
        'is_private': athlete.get('profileVisibilitySetting') not in (None, 'Everyone'),
    }


def _note_profile(page):
    person = _ld_person(page)
    username = _search_group(r'^https://note\.com/([^/?#]+)$', person.get('url') or '')
    if not username:
        return {}
    links = _ld_same_as(person)
    return {
        'username': username,
        'fullname': person.get('name'),
        'bio': person.get('description'),
        'image': _ld_image(person),
        'created_at': person.get('_created'),
        'twitter_username': _handle_from(links, 'x.com') or _handle_from(links, 'twitter.com'),
        'links': links or None,
    }


def _ultimate_guitar_profile(page):
    person = _ld_person(page)
    if not person.get('identifier'):
        return {}
    return {
        'uid': person.get('identifier'),
        'username': person.get('alternateName'),
        'fullname': person.get('name') or None,
        'created_at': person.get('_created'),
        'updated_at': person.get('_modified'),
        'follower_count': _ld_counts(person).get('FollowAction'),
    }


def _laracasts_profile(page_json):
    """Laracasts is an Inertia app: the profile is the profileUser prop of the
    JSON in <script data-page="app">."""
    props = json.loads(page_json).get('props') or {}
    profile_user = props.get('profileUser') or {}
    user = profile_user.get('data') or {}
    if not user.get('username'):
        return {}
    profile = user.get('profile') or {}
    experience = user.get('experience') or {}
    stats = profile_user.get('stats') or {}
    return {
        'uid': user.get('id'),
        'username': user.get('username'),
        'fullname': profile.get('full_name'),
        'bio': profile.get('bio'),
        'image': user.get('avatar'),
        'location': profile.get('location'),
        'website': profile.get('website'),
        'twitter_username': profile.get('twitter'),
        'github_username': profile.get('github'),
        'company': profile.get('employment'),
        'occupation': profile.get('job_title'),
        'is_looking_for_job': bool(profile.get('available_for_hire')),
        'level': experience.get('level'),
        'points': _digits(str(experience.get('points') or '')),
        'achievement_count': len(user.get('achievements') or []),
        'created_ago': (user.get('dateSegments') or {}).get('created_diff'),
        'replies_count': stats.get('repliesCount'),
        'favorites_count': stats.get('favoritesCount'),
    }


def _genius_user(page):
    """Genius renders the profile client-side from the user record it preloads
    into a data-preload_data attribute."""
    for raw in re.findall(r'data-preload_data="([^"]*)"', page):
        try:
            data = json.loads(html.unescape(raw))
        except ValueError:
            continue
        user = data.get('user') if isinstance(data, dict) else None
        if not isinstance(user, dict) or not user.get('login'):
            continue
        stats = user.get('stats') or {}

        def own(url):
            # accounts without a picture get the site's placeholders
            return None if not url or '/images/default_' in url else url

        return {
            'uid': user.get('id'),
            'username': user.get('login'),
            'fullname': user.get('name') if user.get('name') != user.get('login') else None,
            'bio': user.get('about_me_summary'),
            'image': own(safe_deep_get(user, 'avatar', 'medium', 'url')),
            'image_bg': own(user.get('header_image_url')),
            'role': user.get('human_readable_role_for_display'),
            'is_verified': user.get('is_verified'),
            'reputation': user.get('iq'),
            'follower_count': user.get('followers_count'),
            'following_count': user.get('followed_users_count'),
            'genius_annotations_count': stats.get('annotations_count'),
            'comments_count': stats.get('comments_count'),
            'posts_count': stats.get('forum_posts_count'),
            'answers_count': stats.get('answers_count'),
        }
    return {}


def _speakerdeck_profile(page):
    header = _search_group(r'(<h1>[\s\S]*?</ul>\s*</div>\s*</div>\s*</div>)', page)
    if not header:
        return {}
    name_cell = _search_group(r'<div class="col col-12 col-md-auto mb-3 mb-lg-0">([\s\S]*?)</div>', header) or ''
    # PRO accounts carry a badge in front of the name
    is_pro = 'badge-pro' in name_cell
    username = _strip_tags(re.sub(r'<span class="badge[^"]*">[\s\S]*?</span>', '', name_cell))
    if not username:
        return {}

    def count(sub):
        return _digits(_search_group(r'<a class="" href="/' + re.escape(username) + sub + r'">\s*([\d,]+)', page))

    details = _search_group(r'<div class="profile-details">([\s\S]*?)</div>', page) or ''
    return {
        'username': username,
        'fullname': _strip_tags(_search_group(r'<h1>([\s\S]*?)</h1>', header)),
        'is_pro': is_pro,
        'image': _search_group(r'<img [^>]*class="avatar avatar-lg"[^>]*src="([^"]+)"', page),
        'bio': _strip_tags(_search_group(r'<div class="profile-bio[^"]*">([\s\S]*?)</div>', page)),
        'website': _search_group(r'<a [^>]*href="(https?://[^"]+)"', details),
        'posts_count': count(''),
        'following_count': count('/following'),
        'follower_count': count('/followers'),
        'favorites_count': count('/stars'),
    }


def _musicbrainz_editor(page):
    """A MusicBrainz editor page (/user/<name>). The labels of the profile table
    are English unless the visitor picked a language, which maigret does not."""
    username = _search_group(r'<h1><a href="/user/[^"]+">[\s\S]*?<bdi>([^<]+)</bdi>', page)
    table = _search_group(r'<table class="profileinfo"[^>]*>([\s\S]*?)</table>', page)
    if not (username and table):
        return {}
    rows = {}
    for label, value in re.findall(r'<tr[^>]*><th>([^<]+):</th><td>([\s\S]*?)</td></tr>', table):
        rows[label.strip()] = value
    since = _strip_tags(rows.get('Member since'))
    subscribers = _search_group(r'^\s*(\d+)', _strip_tags(rows.get('Subscribers')) or '')
    languages = [_strip_tags(li) for li in re.findall(r'<li>([\s\S]*?)</li>', rows.get('Languages') or '')]
    avatar_tag = _search_group(r'<h1><a [^>]*>(<img [^>]*>)', page) or ''
    avatar = None if 'no-avatar' in avatar_tag else _search_group(r'src="([^"]+)"', avatar_tag)
    return {
        'username': html.unescape(username),
        'role': _strip_tags(rows.get('User type')),
        'gender': _strip_tags(rows.get('Gender')),
        'location': _strip_tags(rows.get('Location')),
        # the oldest accounts read "The early days of the project"
        'created_at': since if since and since[:1].isdigit() else None,
        'website': _search_group(r'href="(https?://[^"]+)"', rows.get('Homepage') or ''),
        'bio': _strip_tags(rows.get('Bio')),
        'languages': languages or None,
        'follower_count': subscribers,
        'image': avatar,
        'edit_count': _digits(_search_group(r'<tr><th>Total</th><td>([\d,]+)</td></tr>', page)),
    }


def _speedrun_user(next_data):
    summary = safe_deep_get(json.loads(next_data), 'props', 'pageProps', 'summary') or {}
    user = summary.get('user') or {}
    if not user.get('id'):
        return {}
    stats = summary.get('userStats') or {}

    def when(stamp):
        seconds = (stamp or {}).get('seconds')
        return parse_datetime(seconds) if seconds else None

    image = next((a.get('path') for a in user.get('staticAssets') or [] if a.get('assetType') == 'image'), None)
    links = [c.get('value') for c in summary.get('userSocialConnectionList') or []
             if str(c.get('value') or '').startswith('http')]
    return {
        'uid': user.get('id'),
        'username': user.get('name'),
        'bio': (summary.get('userProfile') or {}).get('bio'),
        'image': 'https://www.speedrun.com' + image if image else None,
        'location': user.get('areaId'),
        'pronouns': user.get('pronouns') or None,
        'created_at': when(user.get('signedUpAt')),
        'latest_activity_at': when(user.get('lastOnlineAt')),
        'follower_count': stats.get('followers'),
        'comments_count': stats.get('commentsPosted'),
        'topics_count': stats.get('threadsCreated'),
        'speedrun_runs_count': stats.get('runs'),
        'links': links or None,
    }


def _rubygems_profile(page):
    username = _search_group(r'<h1 class="[^"]*">Profile of ([^<]+)</h1>', page)
    if not username:
        return {}

    def stat(label):
        return _digits(_search_group(r'>' + label + r'</dt>\s*<dd[^>]*>([^<]+)</dd>', page))

    avatar = _search_group(r'<img id="profile_gravatar"[^>]*src="([^"]+)"', page)
    return {
        'uid': _search_group(r'/users/(\d+)/avatar', avatar or ''),
        'username': html.unescape(username),
        'image': ('https://rubygems.org' if avatar.startswith('/') else '') + html.unescape(avatar) if avatar else None,
        'rubygems_gems_count': stat('Total gems'),
        'rubygems_downloads_count': stat('Total downloads'),
        'website': _search_group(r'<a [^>]*id="profile-website"[^>]*href="([^"]+)"', page),
        'twitter_username': _search_group(r'href="https://(?:twitter|x)\.com/([^"/?]+)"[^>]*>\s*(?:<[^>]+>\s*)*@', page),
    }


def _unmasked(value):
    """LinkedIn shows logged-out visitors some strings as runs of asterisks."""
    if isinstance(value, str) and value.strip() and not re.fullmatch(r'[*\s]+', value):
        return value.strip()
    return None


def _linkedin_person(page):
    """A public LinkedIn profile (/in/<vanity>) as served to a logged-out visitor:
    the ld+json Person, with the parts LinkedIn masks for such visitors dropped."""
    person = _ld_person(page)
    username = _search_group(r'linkedin\.com/in/([^/?#]+)', person.get('url') or '')
    if not username:
        return {}
    image = person.get('image')
    address = person.get('address') or {}
    works_for = [o for o in person.get('worksFor') or [] if isinstance(o, dict)]
    return {
        'username': username,
        'fullname': _unmasked(person.get('name')),
        'bio': _unmasked(person.get('description')),
        'image': image.get('contentUrl') if isinstance(image, dict) else image,
        'location': _unmasked(address.get('addressLocality')),
        'country_code': _unmasked(address.get('addressCountry')),
        'occupation': next((_unmasked(t) for t in person.get('jobTitle') or [] if _unmasked(t)), None),
        'company': next((_unmasked(o.get('name')) for o in works_for if _unmasked(o.get('name'))), None),
        'languages': [l.get('name') for l in person.get('knowsLanguage') or [] if isinstance(l, dict) and l.get('name')] or None,
        'follower_count': _ld_counts(person).get('Follows'),
    }


def _issuu_publisher(page):
    """Issuu's profile (/<name>) is a Next.js app. The publisher object comes as
    plain JSON in the React Server Components payload, which is what maigret
    asks for (it sends `RSC: 1`), and backslash-escaped inside a
    self.__next_f chunk of the HTML page a browser gets."""
    raw = _search_group(r'"publisher":(\{"about"[\s\S]*?"kind":"\w+"\})', page)
    if raw is None:
        escaped = _search_group(r'\\"publisher\\":(\{\\"about[\s\S]*?\\"kind\\":\\"\w+\\"\})', page)
        raw = json.loads('"' + escaped + '"') if escaped else None
    if not raw:
        return {}
    publisher = json.loads(raw)
    if not publisher.get('username'):
        return {}
    social = publisher.get('social') or []
    return {
        'username': publisher.get('username'),
        'fullname': publisher.get('displayName'),
        'bio': publisher.get('about'),
        'city': publisher.get('city'),
        'country': publisher.get('country'),
        'website': publisher.get('website'),
        'links': [s.get('url') if isinstance(s, dict) else s for s in social] or None,
        'created_at': publisher.get('signupYear'),
        'follower_count': publisher.get('subscriberCount'),
        'posts_count': publisher.get('documentCount'),
        'is_organization': publisher.get('kind') not in (None, 'user'),
    }


def _vinted_member_search(page):
    """Read the member a Vinted member search found under the searched name.

    Vinted's profile URLs take the numeric member id, so a username is looked
    up through the member search (/member/general/search?search_text=<name>),
    which matches by prefix: "jan" lists "jan", "jansen", "jan_1"... Only the
    result whose login is the searched name, read from the search box the page
    echoes back, is taken; any other answer yields nothing. The results are in
    the React Server Components payload, a JSON string pushed to
    self.__next_f.
    """
    searched = _search_group(r'<input id="search_text"[^>]*\bvalue="([^"]*)"', page)
    if not searched:
        return {}
    searched = html.unescape(searched).strip().lower()
    member = None
    for chunk in re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page):
        if '\\"users\\":[' not in chunk:
            continue
        text = json.loads(chunk)
        start = text.find('"users":[')
        try:
            found = json.JSONDecoder().raw_decode(text, start + len('"users":'))[0]
        except ValueError:
            continue
        member = next((u for u in found if isinstance(u, dict)
                       and str(u.get('login', '')).lower() == searched), None)
        break
    if not member:
        return {}
    host = _search_group(r'<link rel="canonical" href="(https://[^/"]+)/', page)
    reputation = member.get('feedbackReputation')
    business = member.get('businessAccountName')
    return {
        'uid': member.get('id'),
        'username': member.get('login'),
        'fullname': business if isinstance(business, str) and not business.startswith('$')
        and business != member.get('login') else None,
        'image': member.get('photoUrl'),
        'rating': round(reputation * 5, 1) if isinstance(reputation, (int, float)) else None,
        'reviews_count': member.get('feedbackCount'),
        'is_business': member.get('isBusiness'),
        'url': f"{host}/member/{member['id']}" if host and member.get('id') else None,
    }


from base64 import b64decode


from datetime import datetime, timezone


def _ld_owner(page):
    """The profile owner in a page's JSON-LD, whichever way the site nests it.

    Sites publish the same schema.org data as a bare Person, as the `mainEntity`
    of a ProfilePage or inside an `@graph`. The node with the most properties
    wins, since the others are usually `{"@id": ...}` stubs pointing at it.
    `_page_url` carries the canonical address, for sites whose `url` property is
    the member's own website.
    """
    found = []
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>([\s\S]*?)</script>', page):
        try:
            data = json.loads(block, strict=False)
        except ValueError:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get('@graph'), list):
                nodes = nodes + node['@graph']
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get('@type') == 'ProfilePage':
                node = node.get('mainEntity')
            if isinstance(node, dict) and node.get('@type') in ('Person', 'MusicGroup', 'RealEstateAgent'):
                found.append(node)
    if not found:
        return {}
    person = dict(max(found, key=len))
    if not person.get('name'):
        return {}
    tag = re.search(r'<link[^>]*rel="canonical"[^>]*>', page) or re.search(r'<meta[^>]*"og:url"[^>]*>', page)
    url = re.search(r'(?:href|content)="([^"]+)"', tag.group(0)) if tag else None
    person['_page_url'] = url.group(1) if url else person.get('url') or person.get('@id')
    return person


def _ld_address(person):
    address = person.get('address') or person.get('workLocation') or person.get('homeLocation') or {}
    if isinstance(address, list):
        address = address[0]
    if isinstance(address, dict) and isinstance(address.get('address'), dict):
        address = address['address']
    return address if isinstance(address, dict) else {'name': address}


def _ld_country(person):
    country = _ld_address(person).get('addressCountry')
    return country.get('name') if isinstance(country, dict) else country


def _ld_owner_image(person):
    image = person.get('image')
    if isinstance(image, list):
        image = image[0]
    return image.get('url') if isinstance(image, dict) else image


def _ld_count(person, action, prop='interactionStatistic'):
    counters = person.get(prop) or []
    for counter in counters if isinstance(counters, list) else [counters]:
        kind = counter.get('interactionType')
        kind = kind.get('@type') if isinstance(kind, dict) else kind
        if str(kind).endswith(action):
            return counter.get('userInteractionCount')
    return None


def _ld_company(person):
    works = person.get('worksFor') or []
    works = works if isinstance(works, list) else [works]
    return ', '.join(w['name'] for w in works if w.get('name'))


def _url_tail(url):
    """Last path segment of a profile address."""
    return unquote(urlparse(url).path.rstrip('/').rsplit('/', 1)[-1]).lstrip('@')


def _http_links(*urls):
    """The real addresses among `urls`, in order and without repeats."""
    return list(dict.fromkeys(u.strip() for u in urls if isinstance(u, str) and re.match(r'https?://\S+$', u.strip())))


# Shared by the sites that describe a member in schema.org terms (`_ld_owner`).
_LD_PERSON_FIELDS = {
    'username': lambda x: _url_tail(x['_page_url']),
    'fullname': lambda x: x.get('name'),
    'bio': lambda x: x.get('description'),
    'image': _ld_owner_image,
    'occupation': lambda x: x.get('jobTitle'),
    'company': _ld_company,
    'country': lambda x: _ld_country(x) if len(_ld_country(x)) != 2 else None,
    'country_code': lambda x: _ld_country(x) if len(_ld_country(x)) == 2 else None,
    'city': lambda x: _ld_address(x).get('addressLocality'),
    'links': lambda x: _http_links(*([x['sameAs']] if isinstance(x['sameAs'], str) else x['sameAs'])),
    'follower_count': lambda x: _ld_count(x, 'FollowAction'),
}


def _ld_scheme(url_hint, flags, **fields):
    return {
        'url_hints': (url_hint,),
        'flags': flags,
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_ld_owner, json.dumps],
        'fields': {k: v for k, v in {**_LD_PERSON_FIELDS, **fields}.items() if v},
    }


def _rsc_rows(page):
    """Decode the rows a Next.js App Router page streams in `__next_f` chunks.

    A row is `<hex id>:<json>\\n`, or `<hex id>:T<hex length>,<text>` for long
    strings; that length counts UTF-8 bytes, so the stream is cut as bytes.
    """
    stream = ''.join(
        json.loads(chunk) for chunk in re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page)
    ).encode('utf-8', 'replace')
    rows, pos = {}, 0
    head = re.compile(rb'\s*([0-9a-f]*):(?:T([0-9a-f]+),)?')
    while pos < len(stream):
        match = head.match(stream, pos)
        if match and match.group(2):
            end = match.end() + int(match.group(2), 16)
            rows[match.group(1).decode()] = stream[match.end():end].decode('utf-8', 'replace')
        else:
            end = stream.find(b'\n', pos)
            end = len(stream) if end < 0 else end + 1
            if match:
                try:
                    rows[match.group(1).decode()] = json.loads(stream[match.end():end])
                except ValueError:
                    pass
        pos = max(end, pos + 1)
    return rows


def _rsc_resolve(value, rows, depth=0):
    """Replace React's `$` placeholders: `$undefined`, `$D<date>`, `$<row id>`."""
    if depth > 6:
        return value
    if isinstance(value, dict):
        return {k: _rsc_resolve(v, rows, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_rsc_resolve(v, rows, depth + 1) for v in value]
    if isinstance(value, str) and value.startswith('$'):
        if value == '$undefined':
            return None
        if value.startswith('$D'):
            return value[2:]
        if value.startswith('$$'):
            return value[1:]
        if value[1:] in rows:
            return _rsc_resolve(rows[value[1:]], rows, depth + 1)
    return value


def _rsc_object(*keys):
    """Transform: the first object in the page's RSC stream that has all `keys`."""
    def transform(page):
        rows = _rsc_rows(page)
        queue = list(rows.values())
        while queue:
            node = queue.pop(0)
            if isinstance(node, dict):
                if all(k in node for k in keys):
                    return _rsc_resolve(node, rows)
                queue.extend(node.values())
            elif isinstance(node, list):
                queue.extend(node)
        return {}
    return transform


def _next_object(*path):
    """Transform: the object at `path` under `pageProps` of `__NEXT_DATA__`."""
    def transform(page):
        block = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', page)
        node = json.loads(block.group(1))['props'] if block else None
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        return node or {}
    return transform


def _inertia_object(*path):
    """Transform: the object at `path` under `props` of an Inertia page.

    The state sits in a `data-page` attribute, or since Inertia 2 in a script tag.
    """
    def transform(page):
        states = [html.unescape(raw) for raw in re.findall(r'data-page="(\{[^"]+)"', page)]
        states += re.findall(r'<script[^>]*data-page="app"[^>]*>([\s\S]*?)</script>', page)
        for raw in states:
            node = json.loads(raw).get('props')
            for key in path:
                node = node.get(key) if isinstance(node, dict) else None
            if node:
                return node
        return {}
    return transform


def _nuxt_object(*keys):
    """Transform: the first object with all `keys` in a `__NUXT_DATA__` payload.

    Nuxt flattens its state into one array whose objects hold indexes into that
    array; `["Reactive", n]`-style pairs are wrappers around entry `n`.
    """
    def transform(page):
        block = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>([\s\S]*?)</script>', page)
        table = json.loads(block.group(1)) if block else []

        def resolve(index, depth=0):
            if type(index) is not int or not 0 <= index < len(table) or depth > 8:
                return None
            value = table[index]
            if isinstance(value, dict):
                return {k: resolve(v, depth + 1) for k, v in value.items()}
            if isinstance(value, list):
                if value and isinstance(value[0], str):
                    return resolve(value[1], depth + 1) if len(value) > 1 else None
                return [resolve(v, depth + 1) for v in value]
            return value

        for i, entry in enumerate(table):
            if isinstance(entry, dict) and all(k in entry for k in keys):
                return resolve(i)
        return {}
    return transform


def _object_scheme(url_hint, flags, transform, fields):
    return {
        'url_hints': (url_hint,),
        'flags': flags,
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [transform, json.dumps],
        'fields': fields,
    }


def _bs_links(soup, selector):
    return _http_links(*(a.get('href') for a in soup.select(selector))) or None


def _bs_text(soup, selector):
    node = soup.select_one(selector)
    return node.get_text(' ', strip=True) or None if node else None


def _ms_date(value):
    return datetime.fromtimestamp(int(value) / 1000, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def _guns_lol_socials(user):
    """{network: value}; an address or a bare handle, and the email in base64."""
    socials = {i['social']: i['value'] for i in user['config']['socials'] if i.get('value')}
    if socials.get('email') and '@' not in socials['email']:
        socials['email'] = b64decode(socials['email']).decode()
    return socials


def _guns_lol_handle(user, name):
    value = _guns_lol_socials(user)[name]
    return _url_tail(value) if '/' in value else value.lstrip('@')


def _torre_link(person, name):
    return next((_url_tail(i['address']) for i in person['links'] if i.get('name') == name), None)


def _peertube_avatar(x):
    # 'avatars' is a list of sizes; before 4.2 it was a single 'avatar' object
    pics = [a for a in x.get('avatars') or [x.get('avatar')] if isinstance(a, dict)]
    if not pics:
        return None
    pic = max(pics, key=lambda a: a.get('width') or 0)
    if pic.get('fileUrl'):
        return pic['fileUrl']
    return f"https://{x['host']}{pic['path']}" if pic.get('path') and x.get('host') else None


_DLE_MONTHS = {
    'янв': 1, 'фев': 2, 'мар': 3, 'апр': 4, 'мая': 5, 'май': 5, 'июн': 6,
    'июл': 7, 'авг': 8, 'сен': 9, 'окт': 10, 'ноя': 11, 'дек': 12,
    'січ': 1, 'лют': 2, 'бер': 3, 'кві': 4, 'тра': 5, 'чер': 6,
    'лип': 7, 'сер': 8, 'вер': 9, 'жов': 10, 'лис': 11, 'гру': 12,
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}


# the labels of the stock userinfo template: Russian, Ukrainian, the English pack
_DLE_LABELS = {
    'username': r'Пользователь|Користувач|User',
    'fullname': r'Полное имя|Имя|Full name',
    'role': r'Группа|Група|Group',
    'location': r'Место жительства|Откуда|Місце проживання|Location|Residence',
    'created_at': (r'Дата регистрации|Регистрация|Зарегистрирован|Реєстрація'
                   r'|Registration date|Date of registration|Register date|Registration|Registered'),
    'latest_activity_at': (r'Последнее посещение|Последняя активность|Последний визит|Последний вход'
                           r'|Заходил\(а\)|Заходив\(ла\)|Last visit|Last date'),
    'posts_count': r'Количество публикаций|Кол-во публикаций|Публикаций|Number of publications',
    'comments_count': (r'Количество комментариев|Кол-во комментариев|Всего комментариев|Комментариев'
                       r'|Number of comments'),
}


# what stands where a value would be when the field is empty: a placeholder, the label
# that comes next (any above, or one of a form beside the profile), the first menu link
_DLE_NOT_A_VALUE = {
    'неизвестно', 'не указано', 'не указан', 'unknown', 'not specified', '-', '—',
    'о себе', 'немного о себе', 'номер icq', 'статус', 'подпись', 'рейтинг',
    'логин', 'пароль', 'login', 'password', 'e-mail', 'главная', 'home',
} | {label.replace('\\', '').lower() for labels in _DLE_LABELS.values() for label in labels.split('|')}


# how far from the registration date, in characters of page text, a profile field can be
_DLE_BLOCK = 1500


def _dle_date(text):
    """'29 ноября 2021, 19:30' -> '2021-11-29T19:30'. None for anything without a
    day, a month name and a year: DLE also prints "Сегодня, 12:10" and "2 часа назад"."""
    match = re.search(r'(\d{1,2})\s+([^\W\d]{3})[^\W\d]*\.?\s+(\d{4})(?:\D{1,4}(\d{1,2}):(\d{2}))?', text or '')
    month = _DLE_MONTHS.get(match.group(2).lower()) if match else None
    if not month:
        return None
    date = '%s-%02d-%02d' % (match.group(3), month, int(match.group(1)))
    return date + ('T%02d:%s' % (int(match.group(4)), match.group(5)) if match.group(4) else '')


def _dle_labelled(text, labels, read, colon=False):
    """The first value after one of `labels` that `read` accepts, as (read value, position).

    A label is a whole element: "Label: value", "Label:|value" or, when the template
    writes no colons, "|Label|value|". Once the label is found with a colon, the bare
    form is not tried: the same word without one is a menu link or a tab.
    """
    forms = [r'\s*:+\s*\|?'] if colon else [r'\s*:+\s*\|?', r'\s*\|']
    for gap in forms:
        matches = list(re.finditer(r'\|\s*(?:' + labels + r')' + gap + r'\s*([^|]*?)\s*(?=\||$)', text, re.I))
        for match in matches:
            value = match.group(1)
            # an empty field is followed straight by the next label, "Label:" or "Label: value"
            if (not value or value[0] == '\0' or value.lower() in _DLE_NOT_A_VALUE
                    or re.search(r':(?!\d\d\b)', value)):
                continue
            if read(value):
                return read(value), match.start()
        if matches:
            break
    return None, None


def _dle_profile(page, request_url=None):
    """Read a DataLife Engine user page, /user/<name>/ or ?subaction=userinfo&user=<name>.

    Every site ships its own userinfo template, so no class or id is shared. What
    the templates keep are the labels of the stock ones: "Регистрация:", "Заходил(а):",
    "Группа:", "Полное имя:" and so on, each followed by its value in the same or the
    next element. The page is flattened to text with the tags as separators and each
    value is read after its label.

    The same labels stand under every comment of an article, so first the page has
    to be a profile: asked for by a user URL, or pointing at one in its canonical
    link, og:url or the profile's RSS link. Then it needs a registration date with a
    year after its label; the login box on every DLE page has a "Регистрация" link,
    but no date. The other fields are looked for only around that date, not in the
    menu or a sidebar, and the avatar is the /uploads/fotos/ image nearest to it:
    comment widgets show other people's.

    Counts are read only after a label with a colon: templates that drop it put the
    number before the label as often as after.
    """
    user_url = r'/user/[^/"?]+/?(?:["?]|$)|[?&]subaction=userinfo\b'
    pointers = re.findall(r'<link\b[^>]*rel="canonical"[^>]*>|<meta\b[^>]*property="og:url"[^>]*>', page)
    rss_name = _search_group(r'/user/([^/"\'?]+)/rss\.xml', page)
    if not (rss_name or re.search(user_url, request_url or '') or any(re.search(user_url, tag) for tag in pointers)):
        return '{}'

    body = re.sub(r'<(script|style)\b[\s\S]*?</\1>', '', page)
    # avatars survive the flattening as "\0<src>" so that their place in the text is known
    body = re.sub(r'<img\b[^>]*\ssrc="([^"]*/uploads/fotos/[^"]+)"[^>]*>', '|\0\\1|', body)
    text = '|' + re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '|', body)))
    text = re.sub(r'(?:\| *)+', '|', text)

    created_at, at = _dle_labelled(text, _DLE_LABELS['created_at'], _dle_date)
    if not created_at:
        return '{}'
    start = max(0, at - _DLE_BLOCK)
    block = text[start:at + _DLE_BLOCK]

    def field(name, read=lambda value: value, colon=False):
        return _dle_labelled(block, _DLE_LABELS[name], read, colon)[0]

    def number(name):
        return field(name, lambda value: re.sub(r'\D', '', _search_group(r'^(\d[\d\s]*)', value) or ''), colon=True)

    avatars = [(abs(match.start() - (at - start)), match.group(1)) for match in re.finditer(r'\0([^|]+)', block)]
    image = min(avatars)[1].strip() if avatars else None
    if image and not re.match(r'(?:https?:)?//', image):
        image = urljoin(request_url, image) if request_url else None

    return json.dumps({
        'username': unquote(rss_name) if rss_name else field('username', colon=True),
        'fullname': field('fullname'),
        'image': image,
        'role': field('role'),
        'location': field('location'),
        'created_at': created_at,
        'latest_activity_at': field('latest_activity_at', _dle_date),
        'posts_count': number('posts_count'),
        'comments_count': number('comments_count'),
    })


schemes = {
    # IMPORTANT: extract() returns the FIRST matching scheme.
    # More specific schemes (more/stricter flags) must come BEFORE
    # generic ones to avoid shadowing. Example: 'Wikipedia user API'
    # (flags: "batchcomplete" + "editcount") before 'Fandom MediaWiki API'
    # (flags: "batchcomplete" + "query" + "users").

    # unactual
    'Twitter HTML': {
        'url_hints': ('twitter.com', 'x.com', 'twimg.com'),
        'flags': ['abs.twimg.com', 'moreCSSBundles'],
        'regex': r'{&quot;id&quot;:(?P<uid>\d+),&quot;id_str&quot;:&quot;\d+&quot;,&quot;name&quot;:&quot;(?P<username>.*?)&quot;,&quot;screen_name&quot;:&quot;(?P<name>.*?)&quot;'
    },
    # QQ Qzone portrait: users.qzone.qq.com/fcg-bin/cgi_get_portrait.fcg?uins={qq}
    # JSONP array: ["<avatar_url>",<size>,...,"<nickname>",0]; empty nickname = no such account
    'QQ Qzone portrait': {
        'url_hints': ('qzone.qq.com', 'cgi_get_portrait'),
        'flags': ['portraitCallBack('],
        'regex': r'portraitCallBack\(\{"\d+":\["(?P<image>[^"]*)"(?:,-?\d+)+,"(?P<fullname>[^"]+)"',
    },
    # Bilibili user card: api.bilibili.com/x/web-interface/card?mid={uid}
    'Bilibili card': {
        'url_hints': ('api.bilibili.com', 'web-interface/card'),
        'flags': ['"card":{', '"mid":'],
        'regex': r'^({.+})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x['data']['card'].get('mid'),
            'fullname': lambda x: x['data']['card'].get('name'),
            'image': lambda x: x['data']['card'].get('face'),
            'bio': lambda x: x['data']['card'].get('sign'),
            'sex': lambda x: x['data']['card'].get('sex'),
            'fans': lambda x: x['data']['card'].get('fans'),
        },
    },
    # https://shadowban.eu/.api/user
    # https://gist.github.com/superboum/ab31bc4c85c731b9e89ebda5eaed9a3a
    'Twitter Shadowban': {
        'url_hints': ('twitter.com', 'x.com', 'shadowban.eu'),
        'flags': ['"timestamp"', '"profile": {', 'has_tweets'],
        'regex': r'^({.+?})$',
        'extract_json': True,
        'fields': {
            'has_tweets': lambda x: x['profile'].get('has_tweets'),
            'username': lambda x: x['profile'].get('screen_name'),
            'is_exists': lambda x: x['profile'].get('exists'),
            'is_suspended': lambda x: x['profile'].get('suspended'),
            'is_protected': lambda x: x['profile'].get('protected'),
            'has_ban': lambda x: x.get('tests', {}).get('ghost', {}).get('ban'),
            'has_banned_in_search_suggestions': lambda x: not x['tests']['typeahead'] if x.get('tests', {}).get('typeahead') else None,
            'has_search_ban': lambda x: not x['tests']['search'] if x.get('tests', {}).get('search') else None,
            'has_never_replies': lambda x: not x['tests']['more_replies']['tweet'] if x.get('tests', {}).get('more_replies', {}).get('tweet') else None,
            'is_deboosted': lambda x: x['tests']['more_replies']['ban'] if x.get('tests', {}).get('more_replies', {}).get('ban') else None,
        }
    },
    'Twitter GraphQL API': {
        # X API may emit fields before "id" inside user{...}; keep flags aligned with live JSON
        'url_hints': ('twitter.com', 'x.com', 'twimg.com'),
        'flags': ['{"data":{"user"', '"legacy":'],
        'regex': r'^{"data":{"user":({.+})}}$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(www.)?twitter.com/(?P<username>[^/]+).*',
                'to': 'https://twitter.com/i/api/graphql/ZRnOhhXPwue_JGILb9TNug/UserByScreenName?variables=%7B%22screen_name%22%3A%22{username}%22%2C%22withHighlightedLabel%22%3Atrue%7D',
            }
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'fullname': lambda x: x.get('legacy', {}).get('name'),
            'bio': lambda x: x.get('legacy', {}).get('description'),
            'created_at': lambda x: parse_datetime_str(x.get('legacy', {}).get('created_at', '')),
            'image': lambda x: x.get('legacy', {}).get('profile_image_url_https', '').replace('_normal', ''),
            'image_bg': lambda x: x.get('legacy', {}).get('profile_banner_url'),
            'is_protected': lambda x: x.get('legacy', {}).get('protected'),
            'follower_count': lambda x: x.get('legacy', {}).get('followers_count'),
            'following_count': lambda x: x.get('legacy', {}).get('friends_count'),
            'location': lambda x: x.get('legacy', {}).get('location'),
            'favourites_count': lambda x: x.get('legacy', {}).get('favourites_count'),
            'links': lambda x: [y.get('expanded_url') for y in x.get('legacy', {}).get('entities', {}).get('url', {}).get('urls', [])],
        }
    },
    'Facebook user profile': {
        'url_hints': ('facebook.com', 'fb.com', 'm.facebook.com'),
        'flags': ['<html id="facebook"', 'property="og:title"'],
        'bs': True,
        'fields': {
            'uid': lambda x: x.find('meta', {'property': 'al:android:url'})['content'].replace('fb://profile/', ''),
            'username': lambda x: x.find('meta', {'property': 'og:url'})['content'].strip('/').split('/')[-1],
            'fullname': lambda x: x.find('meta', {'property': 'og:title'})['content'],
            'description': lambda x: x.find('meta', {'property': 'og:description'})['content'],
            'image': lambda x: x.find('meta', {'property': 'og:image'})['content'],
        },
        'url_mutations': [
            {
                'from': r'https?://(?:[\w-]+\.)?(?:facebook\.com|fb\.com)/(?P<username>[^/?#]+)',
                'to': 'https://www.facebook.com/{username}',
                'headers': {'User-Agent': 'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)'},
            },
        ],
    },
    'Facebook group': {
        'url_hints': ('facebook.com', 'fb.com'),
        'flags': ['com.facebook.katana', 'XPagesProfileHomeController'],
        'regex': r'{"imp_id":".+?","ef_page":.+?,"uri":".+?\/(?P<username>[^\/]+?)","entity_id":"(?P<uid>\d+)"}',
    },
    # https://api.github.com/users/torvalds
    'GitHub API': {
        'url_hints': ('api.github.com', 'github.com'),
        'flags': ['gists_url', 'received_events_url'],
        # greedy on purpose: with re.MULTILINE a non-greedy match stops at the
        # first line that ends in `}`, and an authorized request for your own
        # account appends a nested `plan` object as the last key
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'^https?://(?:www\.)?github\.com/(?P<username>[^/?#]+)/?$',
                'to': 'https://api.github.com/users/{username}',
            }
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'image': lambda x: x.get('avatar_url'),
            'created_at': lambda x: x.get('created_at'),
            'location': lambda x: x.get('location'),
            'follower_count': lambda x: x.get('followers'),
            'following_count': lambda x: x.get('following'),
            'fullname': lambda x: x.get('name'),
            'public_gists_count': lambda x: x.get('public_gists'),
            'public_repos_count': lambda x: x.get('public_repos'),
            'twitter_username': lambda x: x.get('twitter_username'),
            'is_looking_for_job': lambda x: x.get('hireable'),
            'gravatar_id': lambda x: x.get('gravatar_id'),
            'bio': lambda x: x['bio'].strip() if x.get('bio', '') else None,
            'company': lambda x: x.get('company'),
            'blog_url': lambda x: x.get('blog'),
        }
    },
    # https://api.github.com/users/torvalds/social_accounts
    # Separate endpoint that lists Bluesky, Mastodon, LinkedIn, YouTube,
    # Twitch, etc. — fields the main /users/{u} response omits.
    'GitHub Social Accounts API': {
        'url_hints': ('api.github.com',),
        'flags': ['"provider":', '"url":', 'https://'],
        'regex': r'^(\[[\s\S]+\])$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: {'accounts': x},
            json.dumps,
        ],
        'url_mutations': [
            {
                'from': r'^https?://(?:www\.)?github\.com/(?P<username>[^/?#]+)/?$',
                'to': 'https://api.github.com/users/{username}/social_accounts',
            }
        ],
        'fields': {
            'links': lambda x: [a['url'] for a in x['accounts'] if a.get('url')] or None,
            'twitter_username': lambda x: _gh_handle_for(x['accounts'], 'twitter'),
            'bluesky_username': lambda x: _gh_handle_for(x['accounts'], 'bluesky'),
            'mastodon_username': lambda x: _gh_handle_for(x['accounts'], 'mastodon'),
            'linkedin_username': lambda x: _gh_handle_for(x['accounts'], 'linkedin'),
            'youtube_username': lambda x: _gh_handle_for(x['accounts'], 'youtube'),
            'twitch_username': lambda x: _gh_handle_for(x['accounts'], 'twitch'),
            'facebook_username': lambda x: _gh_handle_for(x['accounts'], 'facebook'),
            'instagram_username': lambda x: _gh_handle_for(x['accounts'], 'instagram'),
            'reddit_username': lambda x: _gh_handle_for(x['accounts'], 'reddit'),
        }
    },
    'Gitlab API': {
        'url_hints': ('gitlab', 'git.', 'forge', 'code.', 'lab.', 'src.', 'repo', 'scm'),
        # The host literal is gone, and so is public_email: GitLab only started
        # serving that field in 14.x, and requiring it dropped 7 of the 286
        # instances maigret knows. web_url with state is signature enough --
        # GitHub and Gitea both carry avatar_url but neither carries web_url.
        'flags': ['avatar_url', '"web_url"', '"state"'],
        'regex': r'^\[({[\S\s]+?})\]$',
        'extract_json': True,
        'url_mutations': [
            {
                # A GitLab profile is {host}/{username} with nothing in the path to
                # key on, so the host carries the hint. These tokens appear in 281
                # of the 286 instances maigret knows (98.3%); without them the rule
                # would fire on every one-segment URL on the web. Anchored at the
                # end so that {host}/group/project is left alone.
                'from': r'^https?://(?P<host>[^/?#]*(?:gitlab|git|forge|lab\.|code\.'
                        r'|src\.|repo|source|scm|devops|projects)[^/?#]*)'
                        r'/(?P<username>[^/?#]+)/?$',
                'to': 'https://{host}/api/v4/users?username={username}',
            }
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'fullname': lambda x: x.get('name'),
            'username': lambda x: x.get('username'),
            'state': lambda x: x.get('state'),
            'image': lambda x: x.get('avatar_url'),
            'website': lambda x: x.get('web_url') or None,
            'email': lambda x: x.get('public_email') or None,
            'emails': lambda x: ([x['public_email']] if x.get('public_email') else None),
        }
    },
    'Patreon': {
        'url_hints': ('patreon.com',),
        'flags': ['www.patreon.com/api', 'pledge_url'],
        # Patreon moved to Next.js: the old `window.patreon.bootstrap` assignment
        # is gone, the same payload now sits in __NEXT_DATA__ under pageBootstrap.
        'regex': r'<script id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: safe_deep_get(x, 'props', 'pageProps', 'bootstrapEnvelope', 'pageBootstrap', default={}),
            json.dumps,
        ],
        'fields': _PATREON_FIELDS,
    },
    # Patreon is mid-migration: App Router profiles (e.g. /kurzgesagt) ship no
    # __NEXT_DATA__ at all, the same pageBootstrap arrives in an RSC stream.
    'Patreon RSC': {
        'url_hints': ('patreon.com',),
        # RSC payloads are escaped, so the raw body has \"pageBootstrap\", not "pageBootstrap"
        'flags': ['self.__next_f', 'pageBootstrap', 'pledge_url'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_patreon_rsc_bootstrap],
        'fields': _PATREON_FIELDS,
    },
    'Flickr': {
        'url_hints': ('flickr.com',),
        'flags': ['api.flickr.com', 'photostream-models', 'person-profile-models'],
        'regex': r'modelExport:(.*),[\s\S]*auth',
        'extract_json': True,
        'transforms': [
            lambda x: x.replace('%20', ' '),
            lambda x: x.replace('%2C', ','),
            json.loads,
            lambda x: x['main'],
            json.dumps,
        ],
        'fields': {
            'flickr_id': lambda x: x['photostream-models'][0]['owner']['id'],
            'flickr_username': lambda x: x['photostream-models'][0]['owner'].get('pathAlias'),
            'flickr_nickname': lambda x: x['photostream-models'][0]['owner']['username'],
            'fullname': lambda x: x['photostream-models'][0]['owner'].get('realname'),
            'location': lambda x: x['person-profile-models'][0].get('location'),
            'image': lambda x: 'https:' + x['photostream-models'][0]['owner']['buddyicon']['retina'],
            'photos_count': lambda x: x['person-profile-models'][0]['photoCount'],
            'follower_count': lambda x: x['person-contacts-count-models'][0]['followerCount'],
            'following_count': lambda x: x['person-contacts-count-models'][0]['followingCount'],
            'created_at': lambda x: parse_datetime(x['photostream-models'][0]['owner'].get('dateCreated', 0)),
            'is_pro': lambda x: x['photostream-models'][0]['owner'].get('isPro'),
            'is_deleted': lambda x: x['photostream-models'][0]['owner'].get('isDeleted'),
            'is_ad_free': lambda x: x['photostream-models'][0]['owner'].get('isAdFree'),
        }
    },
    'Virgool': {
        # https://virgool.io/@<username> — Persian blog platform; SSR is
        # Next.js 13/14 React Server Components. The profile JSON ships
        # inside `self.__next_f.push([1,"<chunk_id>:<escaped JSON>"])`,
        # so on the wire each `"` of the inner JSON is escape-quoted as
        # `\"`. Both flags are required: gating on `__next_f.push` alone
        # would catch every Next.js site, and `\"followersCount\"` keeps
        # the scheme from firing on Virgool 404 / JS-cookie-wall bodies
        # (none of those contain that substring).
        'url_hints': ('virgool.io',),
        'flags': ['__next_f.push', '\\"followersCount\\"'],
        'regex': r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*\\"followersCount\\"(?:[^"\\]|\\.)*")\]',
        'extract_json': True,
        'transforms': [
            # 1. The captured group is a JS string literal; json.loads
            #    decodes it into the multi-row RSC text.
            json.loads,
            # 2. Walk the rows, find the user object, resolve cross-row refs.
            _virgool_user_row_from_chunk,
            # 3. main.extract() will json.loads(transformed) next, so we
            #    have to hand it back a JSON string.
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name'),
            # Virgool exposes no numeric `id` on the SSR path; `hash` is
            # the stable public profile identifier.
            'uid': lambda x: x.get('hash'),
            'bio': lambda x: x.get('bio'),
            'image': lambda x: x.get('avatar'),
            'follower_count': lambda x: x.get('followersCount'),
            'following_count': lambda x: x.get('followingCount'),
            'feed_url': lambda x: x.get('feed'),
            'profile_url': lambda x: x.get('url'),
            'links': lambda x: _virgool_links(x),
            'twitter_username': lambda x: _virgool_social(x, 'twitter'),
            'linkedin_username': lambda x: _virgool_social(x, 'linkedin'),
            'instagram_username': lambda x: _virgool_social(x, 'instagram'),
            'github_username': lambda x: _virgool_social(x, 'github'),
            'telegram_username': lambda x: _virgool_social(x, 'telegram'),
        },
    },
    'Yandex Disk file': {
        'url_hints': ('yadi.sk', 'disk.yandex', 'yandex.ru'),
        'flags': ["project:'disk-public',page:'icon'", '@yandexdisk', 'yastatic.net'],
        'regex': r'"users":{.*?"uid":"(?P<yandex_uid>\d+)","displayName":"(?P<name>.+?)"',
    },
    'Yandex Disk photoalbum': {
        'url_hints': ('yadi.sk', 'disk.yandex', 'yandex.ru'),
        'flags': ["project:'disk-public',page:'album'"],
        'regex': r'"users":{.*?"uid":"(?P<yandex_uid>\d+)","displayName":"(?P<name>.+?)"',
    },
    'Yandex Music AJAX request': {
        'flags': ['{"success":true,"verified'],
        'regex': r'^(.+)$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://music.yandex.ru/users/(?P<username>[^/]+).*',
                'to': 'https://music.yandex.ru/handlers/library.jsx?owner={username}',
                'headers': {"Referer": "https://music.yandex.ru/users/test/playlists"},
            }
        ],
        'fields': {
            'yandex_uid': lambda x: x['owner']['uid'],
            'username': lambda x: x['owner']['login'],
            'name': lambda x: x['owner']['name'],
            'image': lambda x: get_yandex_profile_pic(x['owner']['avatarHash']),
            'links': lambda x: [link for links in x['profiles'] for link in links['addresses']],
            'is_verified': lambda x: x['verified'],
            'liked_albums': lambda x: x['counts'].get('likedAlbums'),
            'liked_artists': lambda x: x['counts'].get('likedArtists'),
            'has_tracks': lambda x: x.get('hasTracks'),
        }
    },
    'Yandex Q (Znatoki) user profile': {
        'flags': ['Ya.Znatoki'],
        'regex': r'id="restoreData" type="application/json">({.+?})</script>',
        'extract_json': True,
        'transforms': [
            html.unescape,
            json.loads,
            lambda x: x['store']['entities'].get('user', {'':{}})[x['store']['page'].get('userStats', {}).get('id', '')],
            json.dumps,
        ],
        'fields': {
            'yandex_znatoki_id': lambda x: x['id'],
            'yandex_uid': lambda x: x['uuid'],
            'bio': lambda x: x['about'],
            'name': lambda x: x['displayName'],
            'image': lambda x: get_yandex_profile_pic(x.get('avatarId')),
            'is_org': lambda x: x.get('authOrg'),
            'is_banned': lambda x: x['banned'],
            'is_deleted': lambda x: x['deleted'],
            'created_at': lambda x: x['created'],
            'last_answer_at': lambda x: x.get('lastAnswerTime'),
            'rating': lambda x: x['rating'],
            'gender': lambda x: x['sex'],
            'links': lambda x: list(set(filter(lambda x: x, [x['url'], x.get('promoUrl'), x.get('socialContactUrl')]))),
            'verified_categories': lambda x: x.get('verifiedIn'),
            'is_from_q': lambda x: x.get('theqMerged'),
            'is_bad_or_shock': lambda x: x.get('badOrShock'),
            'is_excluded_from_rating': lambda x: x.get('excludeFromRating'),
            'teaser': lambda x: x.get('teaser'),
            'facebook_username': lambda x: x['socialFacebook'],
            'instagram_username': lambda x: x['socialInstagram'],
            'telegram_username': lambda x: x['socialTelegram'],
            'twitter_username': lambda x: x['socialTwitter'],
            'vk_username': lambda x: x['socialVkontakte'],
            'answers_count': lambda x: x.get('stats', {}).get('answersCount'),
            'following_count': lambda x: x.get('stats', {}).get('subscribersCount'),
        }
    },
    # TODO: rework
    'Yandex Market user profile': {
        'flags': ['MarketNode', '{"entity":"user"'],
        'regex': r'>{"widgets":{"@MarketNode/MyArticles/ArticlesGrid.+?"collections":({"publicUser":{"\d+".+?}}})}<',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: list(x['publicUser'].values())[0],
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('login'),
            'yandex_uid': lambda x: x.get('uid'),
            'yandex_public_id': lambda x: x.get('publicId'),
            'fullname': lambda x: x.get('publicDisplayName'),
            'image': lambda x: x.get('avatar').replace('//', 'https://').replace('retina-50', '200'),
            'reviews_count': lambda x: x.get('grades'),
            'is_deleted': lambda x: x.get('isDeleted'),
            'is_hidden_name': lambda x: x.get('isDisplayNameEmpty'),
            'is_verified': lambda x: x.get('verified'),
            'linked_social': lambda x: [{
                'type': a['provider']['name'],
                'uid': a['userid'],
                'username': a['username'],
                'profile_id': a['profile_id']
            } for a in x.get('social')],
            'links': lambda x: list(itertools.chain(*[l.get('addresses') for l in x.get('social', [])])),
        },
    },
    'Yandex Music API': {
        'flags': ['invocationInfo', 'req-id"'],
        'regex': r'^(.+)$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('result', {}),
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('login'),
            'yandex_uid': lambda x: x.get('uid'),
            'yandex_public_id': lambda x: x.get('publicId'),
            'fullname': lambda x: x.get('fullName'),
            'links': lambda x: x.get('socialProfiles'),
            'is_verified': lambda x: x.get('verified'),
            'has_tracks': lambda x: x.get('statistics', {}).get('hasTracks'),
            'liked_users': lambda x: x.get('statistics', {}).get('likedUsers'),
            'liked_by_users': lambda x: x.get('statistics', {}).get('likedByUsers'),
            'liked_artists': lambda x: x.get('statistics', {}).get('likedArtists'),
            'liked_albums': lambda x: x.get('statistics', {}).get('likedAlbums'),
            'ugc_tracks_count': lambda x: x.get('statistics', {}).get('ugcTracks'),
            'is_private_statistics': lambda x: x.get('statistics') == 'private',
            'is_private_social_profiles': lambda x: x.get('socialProfiles') == 'private',
        },
    },
    'Yandex Realty offer': {
        'flags': ['realty.yandex.ru/offer'],
        'regex': r'({"routing":{"currentRoute".+?});',
        'extract_json': True,
        'fields': {
            'your_yuid': lambda x: x['user']['yuid'],
            'your_uid': lambda x: x['user']['uid'],
            'your_wallet_balance': lambda x: x['user']['walletInfo'].get('balance'),
            'your_emails': lambda x: ', '.join(x['user']['emails']),
            'your_name': lambda x: x['user'].get('displayName'),
            'your_username': lambda x: x['user'].get('defaultEmail'),
            'your_phone': lambda x: x['user'].get('defaultPhone'),
            'yandex_uid': lambda x: x['offerCard']['card']['author']['id'],
            'name': lambda x: decode_ya_str(x['offerCard']['card']['author']['profile']['name'])
        }
    },
    'Yandex Collections': {
        'flags': ['<meta name="collections"', '/collections'],
        'regex': r'(?:id="restoreData">)(.+?)<\/script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['entities']['users'].get(x['profileUser'].get('id'), {}),
            json.dumps,
        ],
        'fields': {
            'id': lambda x: x.get('id'),
            'yandex_public_id': lambda x: x.get('public_id'),
            'fullname': lambda x: x.get('display_name'),
            'image': lambda x: get_yandex_profile_pic(x.get('default_avatar_id')),
            'gender': lambda x: x.get('sex'),
            'description': lambda x: x.get('description'),
            'phone_id': lambda x: x.get('phone_id'),
            'company_info': lambda x: x.get('company_info'),
            'likes': lambda x: x['stats'].get('likes'),
            'cards': lambda x: x['stats'].get('cards'),
            'boards': lambda x: x['stats'].get('boards'),
            # TODO: other stats
            'is_passport': lambda x: x.get('is_passport'),
            'is_restricted': lambda x: x.get('is_restricted'),
            'is_forbid': lambda x: x.get('is_forbid'),
            'is_verified': lambda x: x.get('is_verified'),
            'is_km': lambda x: x.get('is_km'),
            'is_business': lambda x: x.get('is_business'),

        }
    },
    'Yandex Collections API': {
        'flags': ['default_avatar_id', 'collections', 'is_passport'],
        'regex': r'^(.+)$',
        'extract_json': True,
        'fields': {
            'id': lambda x: x.get('id'),
            'yandex_public_id': lambda x: x.get('public_id'),
            'fullname': lambda x: x.get('display_name'),
            'image': lambda x: get_yandex_profile_pic(x.get('default_avatar_id')),
            'gender': lambda x: x.get('sex'),
            'description': lambda x: x.get('description'),
            'phone_id': lambda x: x.get('phone_id'),
            'company_info': lambda x: x.get('company_info'),
            'likes': lambda x: x['stats'].get('likes'),
            'cards': lambda x: x['stats'].get('cards'),
            'boards': lambda x: x['stats'].get('boards'),
            # TODO: other stats
            'is_passport': lambda x: x.get('is_passport'),
            'is_restricted': lambda x: x.get('is_restricted'),
            'is_forbid': lambda x: x.get('is_forbid'),
            'is_verified': lambda x: x.get('is_verified'),
            'is_km': lambda x: x.get('is_km'),
            'is_business': lambda x: x.get('is_business'),
        }
    },
    'Yandex Reviews user profile': {
        'flags': ['isInternalYandexNet', 'ReviewFormContent'],
        'regex': r'window.__PRELOADED_DATA = ({[\s\S]+?})\n\s+}catch',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['pageData']['initialState'],
            json.dumps,
        ],
        'fields': {
            'yandex_public_id': lambda x: x.get('pkUser', {}).get('publicId'),
            'fullname': lambda x: decode_ya_str(x.get('pkUser', {}).get('name')),
            'image': lambda x: get_yandex_profile_pic(x.get('pkUser', {}).get('pic')),
            'is_verified': lambda x: x.get('pkUser', {}).get('verified'),
            'reviews_count': lambda x: len(x.get('reviews', {}).get('all', {}).keys()),
            'following_count': lambda x: x.get('subscription', {}).get('subscribersCount'),
            'follower_count': lambda x: x.get('subscription', {}).get('subscriptionsCount'),
        },
    },
    'Yandex Zen user profile': {
        'flags': ['https://zen.yandex.ru/user/', 'zen-lib'],
        'regex': r'\n\s+var data = ({"__[\s\S]+?});\n',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: list(filter(lambda y: '__serverState' in y[0], x.items())),
            lambda x: x[0][1]['channel']['source'],
            json.dumps,
        ],
        'fields': {
            'yandex_public_id': lambda x: x.get('publicId'),
            'fullname': lambda x: x.get('title'),
            'image': lambda x: x.get('logo'),
            'bio': lambda x: x.get('description'),
            'yandex_messenger_guid': lambda x: x.get('messengerGuid'),
            'links': lambda x: x.get('socialLinks'),
            'type': lambda x: x.get('type'),
            'comments_count': lambda x: x.get('userCommentsCount'),
            'status': lambda x: x.get('socialProfileStatus'),
            'following_count': lambda x: x.get('subscribers'),
            'follower_count': lambda x: x.get('subscriptions'),
        },
    },
    'Yandex messenger search API': {
        'flags': ['messages', 'matches', 'users_and_chats'],
        'regex': r'^(.+)$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['data']['users_and_chats']['items'],
            lambda x: x if len(x) == 1 else list(filter(lambda y: y['matches'].get('nickname'), x)),
            lambda x: x[0] if x else {},
            json.dumps,
        ],
        'fields': {
            'fullname': lambda x: x['data']['display_name'],
            'username': lambda x: x['matches'].get('nickname', [None])[0],
            'yandex_messenger_guid': lambda x: x['data']['guid'],
            'registration_status': lambda x: x['data']['registration_status'],
            'image': lambda x: get_yandex_profile_pic(x['data'].get('avatar_id')),
            'yandex_phone_id': lambda x: x['data'].get('phone_id'),
            'yandex_uid': lambda x: x['data'].get('uid'),
        },
    },
    'Yandex messenger profile API': {
        'flags': ['guid', 'registration_status', 'contacts'],
        'regex': r'^(.+)$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['data']['users'][0],
            json.dumps,
        ],
        'fields': {
            'fullname': lambda x: x['display_name'],
            'yandex_messenger_guid': lambda x: x['guid'],
            'registration_status': lambda x: x['registration_status'],
            'image': lambda x: get_yandex_profile_pic(x.get('avatar_id')),
            'yandex_phone_id': lambda x: x.get('phone_id'),
        },
    },
    'Yandex Bugbounty user profile': {
        'flags': ['yandex_bug_bounty_terms_conditions', 'user__pic'],
        'regex': r'upics\.yandex\.net\/(?P<yandex_uid>\d+)[\s\S]+<span>(?P<firstname>.+?)<\/span>\s+<em>(?P<username>.+?)<\/em>([\s\S]+?class="link">(?P<email>.+?)<\/a>)?([\s\S]+?<a href="(?P<url>.+?)" target="_blank" class="link link_social">)?',
    },
    'Yandex O': {
        'flags': ['<PLACEHOLDER>'],  # NOT PRESENT
        'regex': r'<script type="application/json" id="initial-state" nonce=".+?">(.+?)<\/script>',
        'extract_json': True,
        'fields': {
            'yandex_public_id': lambda x: x['publicProfile']['params']['publicUserId'],
            'fullname': lambda x: decode_ya_str(x['publicProfile']['data']['publicProfile']['seller']['name']),
            'image': lambda x: x['publicProfile']['data']['publicProfile']['seller']['avatar']['size_100x100'],
            'score': lambda x: x['publicProfile']['data']['publicProfile']['seller']['userBadge']['score'],
        }
    },
    'VK user profile foaf page': {
        'url_hints': ('vk.com',),
        'flags': ['<foaf:Person>', '<ya:publicAccess>'],
        'bs': True,
        'fields': {
            'is_private': lambda x: x.find('ya:publicaccess').contents[0] == 'allowed',
            'state': lambda x: x.find('ya:profilestate').contents[0],
            'first_name': lambda x: x.find('ya:firstname').contents[0],
            'last_name': lambda x: x.find('ya:secondname').contents[0],
            'fullname': lambda x: x.find('foaf:name').contents[0],
            'gender': lambda x: x.find('foaf:gender').contents[0],
            'created_at': lambda x: parse_datetime_str(x.find('ya:created').get('dc:date')),
            'updated_at': lambda x: parse_datetime_str(x.find('ya:modified').get('dc:date')),
            # 'following_count': lambda x: x.find('ya:subscribedToCount'),
            # 'follower_count': lambda x: x.find('ya:friendsCount'),
            # 'friends_count': lambda x: x.find('ya:subscribersCount'),
            # 'image': lambda x: x.find('foaf:Image'),
            'website': lambda x: x.find('foaf:homepage').contents[0],
            # 'links': lambda x: x.find('foaf:externalProfile'),
        },
    },
    'VK user profile': {
        'url_hints': ('vk.com',),
        'flags': ['<span class="ui_tab_content_new">', '"ownerId":'],
        'url_mutations': [
            {
                'from': r'https?://.*?vk.com/id(?P<vk_id>\d+)',
                'to': 'https://vk.com/foaf.php?id={vk_id}',
            }
        ],
        'regex': r'"ownerId":(?P<vk_id>\d+),"wall".*?"loc":"(?P<vk_username>.*?)","back":"(?P<fullname>.*?)"'
    },
    'VK closed user profile': {
        'url_hints': ('vk.com',),
        'flags': ['error_msg":"This profile is private', 'first_name_nom', 'last_name_gen'],
        'regex': r'<title>(?P<fullname>.*?)<\/title>'
    },
    'VK blocked user profile': {
        'url_hints': ('vk.com',),
        'flags': ['window.vk = {', 'User was deleted or banned'],
        'regex': r'<title>(?P<fullname>.*?)<\/title>'
    },
    'Gravatar': {
        'url_hints': ('gravatar.com', 'en.gravatar.com'),
        'flags': ['gravatar.com\\/avatar', 'thumbnailUrl'],
        'url_mutations': [
            # an avatar URL carries the email hash, which keys the JSON endpoint.
            # Longest alternative first: a sha256 digest must not match as its
            # own first 32 characters, which would ask about a different hash.
            {
                'from': r'gravatar\.com/avatar/(?P<hash>[0-9a-f]{64}|[0-9a-f]{32})',
                'to': 'https://en.gravatar.com/{hash}.json',
            },
            {
                'from': r'https?://.*?gravatar\.com/(?!avatar/)(?P<username>[^/]+)',
                'to': 'https://en.gravatar.com/{username}.json',
            }
        ],
        'regex': r'^(.+?)$',
        'extract_json': True,
        'fields': {
            'gravatar_id': lambda x: x['entry'][0]['id'],
            'image': lambda x: x['entry'][0]['thumbnailUrl'],
            'username': lambda x: x['entry'][0]['preferredUsername'],
            'fullname': lambda x: x['entry'][0].get('name', {}).get('formatted'),
            'name': lambda x: x['entry'][0]['displayName'],
            'location': lambda x: x['entry'][0].get('currentLocation'),
            'emails': lambda x: [y['value'] for y in x['entry'][0].get('emails', [])],
            'links': lambda x: [y['url'] for y in x['entry'][0].get('accounts', [])] + [y['value'] for y in
                                                                                        x['entry'][0].get('urls', [])],
            'bio': lambda x: x['entry'][0].get('aboutMe'),
        }
    },
    'Instagram': {
        'url_hints': ('instagram.com', 'cdninstagram.com'),
        'flags': ['instagram://user?username', '"xig_user_by_username"'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _instagram_profile,
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('full_name') or None,
            'id': lambda x: x.get('pk'),
            'image': lambda x: x.get('profile_pic_url'),
            'bio': lambda x: x.get('biography') or None,
            'links': lambda x: [
                link['url'] for link in (x.get('bio_links') or []) if link.get('url')
            ] or None,
            'is_private': lambda x: x.get('is_private'),
            'is_verified': lambda x: x.get('is_verified'),
            'follower_count': lambda x: x.get('follower_count'),
            'following_count': lambda x: x.get('following_count'),
            'post_count': lambda x: x.get('_post_count'),
        }
    },
    'Instagram API': {
        'url_hints': ('instagram.com', 'cdninstagram.com'),
        'flags': ['{"user":{"pk"', 'profile_pic_url'],
        'regex': r'^(.+?)$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x['user'].get('username'),
            'id': lambda x: x['user'].get('pk'),
            'image': lambda x: x['user'].get('profile_pic_url'),
        }
    },
    'Instagram page JSON': {
        'url_hints': ('instagram.com', 'cdninstagram.com'),
        'flags': ['"logging_page_id":"profilePage', 'profile_pic_url'],
        'regex': r'^(.+?)$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['graphql']['user'],
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('full_name'),
            'id': lambda x: x.get('id'),
            'image': lambda x: x.get('profile_pic_url_hd'),
            'bio': lambda x: x.get('biography'),
            'business_email': lambda x: x.get('business_email'),
            'external_url': lambda x: x.get('external_url'),
            'facebook_uid': lambda x: x.get('fbid'),
            'is_business': lambda x: x.get('is_business_account'),
            'is_joined_recently': lambda x: x.get('is_joined_recently'),
            'is_private': lambda x: x.get('is_private'),
            'is_verified': lambda x: x.get('is_verified'),
            'follower_count': lambda x: x.get('edge_followed_by', {}).get('count'),
            'following_count': lambda x: x.get('edge_follow', {}).get('count'),
        }
    },
    'Instagram GraphQL': {
        'url_hints': ('instagram.com', 'cdninstagram.com'),
        'flags': ['"biography"', '"edge_followed_by"', '"profile_pic_url_hd"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: (x.get('data') or {}).get('user') or {},
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('full_name'),
            'id': lambda x: x.get('id'),
            'image': lambda x: x.get('profile_pic_url_hd'),
            'bio': lambda x: x.get('biography'),
            'business_email': lambda x: x.get('business_email'),
            'external_url': lambda x: x.get('external_url'),
            'facebook_uid': lambda x: x.get('fbid'),
            'is_business': lambda x: x.get('is_business_account'),
            'is_joined_recently': lambda x: x.get('is_joined_recently'),
            'is_private': lambda x: x.get('is_private'),
            'is_verified': lambda x: x.get('is_verified'),
            'follower_count': lambda x: (x.get('edge_followed_by') or {}).get('count'),
            'following_count': lambda x: (x.get('edge_follow') or {}).get('count'),
            'post_count': lambda x: (x.get('edge_owner_to_timeline_media') or {}).get('count'),
            'links': lambda x: [
                link['url'] for link in (x.get('bio_links') or []) if link.get('url')
            ] or None,
            'usernames': lambda x: [
                entity['user']['username']
                for entity in ((x.get('biography_with_entities') or {}).get('entities') or [])
                if (entity.get('user') or {}).get('username')
            ] or None,
        }
    },
    'Spotify API': {
        'url_hints': ('spotify.com', 'open.spotify.com'),
        'flags': ['"uri": "spotify:user:'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('name'),
            'follower_count': lambda x: x.get('followers_count'),
            'following_count': lambda x: x.get('following_count'),
            'image': lambda x: x.get('image_url', ''),
        }
    },
    'EyeEm': {
        'url_hints': ('eyeem.com',),
        'flags': ['window.__APOLLO_STATE__', 'cdn.eyeem.com/thumb'],
        'regex': r'__APOLLO_STATE__ = ({.+?});\n',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: list(filter(lambda x: 'User:' in x[0], x.items()))[0][1],
            json.dumps,
        ],
        'fields': {
            'eyeem_id': lambda x: x['id'],
            'eyeem_username': lambda x: x['nickname'],
            'fullname': lambda x: x['fullname'],
            'bio': lambda x: x['description'],
            'follower_count': lambda x: x['totalFollowers'],
            'friends_count': lambda x: x['totalFriends'],
            'liked_photos': lambda x: x['totalLikedPhotos'],
            'photos': lambda x: x['totalPhotos'],
            'facebook_uid': lambda x: extract_facebook_uid(x['thumbUrl'])
        }
    },
    'Medium RSS': {
        'url_hints': ('medium.com',),
        'flags': ['<rss', 'medium.com', 'Stories by'],
        # the profile page sits behind a Cloudflare challenge for non-browser
        # clients; the author feed does not
        'url_mutations': [{
            'from': r'https?://medium\.com/@(?P<username>[^/?#]+)/?(?:[?#]|$)',
            'to': 'https://medium.com/feed/@{username}',
        }],
        'regex': r'<title><!\[CDATA\[Stories by (?P<fullname>[^\]]+?) on Medium\]\]></title>[\s\S]*?<link>https://medium\.com/@(?P<username>[^?/<\s]+)[\s\S]*?<image>\s*<url>(?P<image>[^<]+)</url>[\s\S]*?<lastBuildDate>(?P<latest_activity_at>[^<]+)</lastBuildDate>',
        'fields': {},
    },
    'Medium': {
        'url_hints': ('medium.com',),
        'flags': ['https://medium.com', 'com.medium.reader'],
        'regex': r'__APOLLO_STATE__ = ({.+})',
        'extract_json': True,
        'transforms': [
            lambda x: json.JSONDecoder().raw_decode(x)[0],
            lambda x: [v for k, v in x.items() if k.startswith('User:')][0],
            json.dumps,
        ],
        'fields': {
            'medium_id': lambda x: x.get('id'),
            'medium_username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name'),
            'bio': lambda x: x.get('bio'),
            'twitter_username': lambda x: x.get('twitterScreenName'),
            'is_suspended': lambda x: x.get('isSuspended'),
            'facebook_uid': lambda x: x.get('facebookAccountId'),
            'is_blocking': lambda x: x.get('isBlocking'),
            'is_muting': lambda x: x.get('isMuting'),
            'post_counts': lambda x: x.get('userPostCounts'),
            'follower_count': lambda x: x.get('socialStats', {}).get('followerCount'),
            'following_count': lambda x: x.get('socialStats', {}).get('followingCount'),
        }
    },
    'Odnoklassniki': {
        'url_hints': ('ok.ru',),
        'flags': ['OK.startupData'],
        'regex': r'path:"/(profile/)?(?P<ok_user_name_id>.+?)",state:".+?friendId=(?P<ok_id>\d+?)"',
    },
    'Habrahabr JSON': {
        'url_hints': ('habr.com', 'habrastorage'),
        # both are structural: habrastorage.org used to be here as well, but it
        # only appears when the author has an avatar
        'flags': ['__PINIA_STATE__', '"authorRefs":'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_habr_profile],
        'fields': {
            'username': lambda x: x.get('alias'),
            'about': lambda x: x.get('speciality') or None,
            'birthday': lambda x: x.get('birthday') or None,
            'gender': lambda x: x.get('gender'),
            'rating': lambda x: x.get('rating'),
            'karma': lambda x: (x.get('scoreStats') or {}).get('score'),
            'fullname': lambda x: x.get('fullname') or None,
            'is_readonly': lambda x: x.get('isReadonly'),
            'location': lambda x: x.get('location') or None,
            'image': lambda x: x.get('avatarUrl') or None,
            'follower_count': lambda x: (x.get('followStats') or {}).get('followersCount'),
            # read followStats a second time instead of the count inside it, so
            # this field came back empty on every profile
            'following_count': lambda x: (x.get('followStats') or {}).get('followCount'),
            'created_at': lambda x: x.get('registerDateTime'),
            'latest_activity_at': lambda x: x.get('lastActivityDateTime'),
            'posts_count': lambda x: (x.get('counterStats') or {}).get('postCount'),
            'comments_count': lambda x: (x.get('counterStats') or {}).get('commentCount'),
        }
    },
    'My Mail.ru': {
        'url_hints': ('my.mail.ru', 'mail.ru'),
        'flags': ['my.mail.ru', 'models/user/journal">'],
        'regex': r'journal">\s+({\s+"name":[\s\S]+?})',
        'extract_json': True,
        'fields': {
            'mail_uid': lambda x: x.get('auId'),
            'mail_id': lambda x: x.get('id'),
            'username': lambda x: x.get('dir').split('/')[-2] if x else '',
            'au_id': lambda x: x.get('auId'),
            'email': lambda x: x.get('email'),
            'name': lambda x: x.get('name'),
            'is_vip': lambda x: x.get('isVip'),
            'is_community': lambda x: x.get('isCommunity'),
            'is_video_channel': lambda x: x.get('isVideoChannel'),
            'image': lambda x: 'https://filin.mail.ru/pic?email=' + x.get('email'),
        }
    },
    'Behance': {
        'url_hints': ('behance.net',),
        'flags': ['behance.net', 'beconfig-store_state'],
        'regex': r'<script type="application/json" id="beconfig-store_state">({.+?})</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('profile', {}).get('user') or x.get('profile', {}).get('owner') or {},
            json.dumps,
        ],
        'url_mutations': [
            {
                'from': r'https?://(www.)?behance.net/(?P<username>[^/]+).*',
                'to': 'https://www.behance.net/{username}/appreciated',
                'headers': {'Cookie': 'ilo0=true'},
            }
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName') or x.get('display_name'),
            'website': lambda x: x.get('website') or None,
            'image': lambda x: next((i['url'] for i in (x.get('images', {}) or {}).get('allAvailable', []) if i.get('width') == 276), None) or (x.get('images', {}) or {}).get('276'),
            'image_bg': lambda x: x.get('bannerImageUrl') or x.get('banner_image_url') or None,
            'company': lambda x: x.get('company') or None,
            'city': lambda x: x.get('city') or None,
            'country': lambda x: x.get('country') or None,
            'location': lambda x: x.get('location') or None,
            'created_at': lambda x: parse_datetime(x.get('createdOn') or x.get('created_on')),
            'occupation': lambda x: x.get('occupation') or None,
            'follower_count': lambda x: (x.get('stats') or {}).get('followers'),
            'following_count': lambda x: (x.get('stats') or {}).get('following'),
            'views_count': lambda x: (x.get('stats') or {}).get('views'),
            'appreciations': lambda x: (x.get('stats') or {}).get('appreciations'),
        }
    },
    'Blogger': {
        'url_hints': ('blogspot.com', 'blogger.com'),
        'flags': ['www.blogger.com/static', 'blogspot.com/feeds/posts'],
        'regex': r'www.blogger.com\/feeds\/(?P<blog_id>\d+)\/posts\/default" \/>\n<link rel="me" href="https:\/\/www.blogger.com\/profile/(?P<uid>\d+)" \/>',
    },
    'D3.ru': {
        'url_hints': ('d3.ru',),
        'flags': ['feedSettingsHandler.subscribe(this', 'd3.ru/static'],
        'regex': r"feedSettingsHandler.subscribe\(this, 'users', '(?P<uid>\d+)'",
    },
    'Gitlab': {
        'url_hints': ('gitlab', 'git.', 'forge', 'code.', 'lab.', 'src.', 'repo', 'scm'),
        # Both the old flag (gitlab-static.net) and the old regex (abuse_reports)
        # are gone from the markup, so this scheme had stopped matching anywhere,
        # gitlab.com included. js-user-profile-actions is what maigret keys on.
        # It earns its place on instances whose API is shut: a blocked or hidden
        # account still renders its numeric id here, and nothing else does.
        'flags': ['js-user-profile-actions'],
        'regex': r'data-user-id="(?P<uid>\d+)"',
    },
    '500px userByUsername API': {
        'url_hints': ('500px.com', 'api-neo.500px.com'),
        'flags': ['{"data":{"userByUsername":', '{"data":{"getUser":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('data', {}).get('userByUsername') or x.get('data', {}).get('getUser') or {},
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('legacyId') or x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName') or ' '.join(filter(None, [x.get('firstName'), x.get('lastName')])) or None,
            'bio': lambda x: x.get('about') or (x.get('userProfile') or {}).get('about') or None,
            'country': lambda x: x.get('country') or (x.get('userProfile') or {}).get('country') or None,
            'city': lambda x: x.get('city') or (x.get('userProfile') or {}).get('city') or None,
            'created_at': lambda x: x.get('registeredAt'),
            'state': lambda x: x.get('state') or None,
            'image': lambda x: x.get('avatar') if isinstance(x.get('avatar'), str) else None,
            'follower_count': lambda x: x.get('followersCount'),
            'website': lambda x: (x.get('socialMedia') or {}).get('website') or None,
            'twitter_username': lambda x: (x.get('socialMedia') or {}).get('twitter') or None,
            'facebook_username': lambda x: (x.get('socialMedia') or {}).get('facebook') or None,
            'instagram_username': lambda x: (x.get('socialMedia') or {}).get('instagram') or None,
        },
    },
    '500px GraphQL API': {
        'url_hints': ('500px.com', 'api-neo.500px.com'),
        'flags': ['{"data":{"profile":{"id"'],
        'url_mutations': [
            {
                'from': r'https://500px.com/p/(?P<username>.+)/?',
                'to': 'https://api-neo.500px.com/graphql?query=query%20ProfileRendererQuery%28%24username%3AString%21%29%7Bprofile%3AgetUser%28username%3A%24username%29%7Bid%20username%20displayName%20about%20city%20country%20state%20avatar%20followersCount%7D%7D&variables=%7B%22username%22%3A%22{username}%22%7D',
            }
        ],
        'regex': r'^{"data":({.+})}$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x['profile']['id'],
            'username': lambda x: x['profile']['username'],
            'fullname': lambda x: x['profile']['displayName'],
            'image': lambda x: x['profile'].get('avatar'),
            'bio': lambda x: x['profile'].get('about') or None,
            'country': lambda x: x['profile'].get('country') or None,
            'city': lambda x: x['profile'].get('city') or None,
            'state': lambda x: x['profile'].get('state') or None,
            'follower_count': lambda x: x['profile'].get('followersCount'),
        }
    },
    'Google Document API': {
        'url_hints': ('docs.google.com', 'drive.google.com', 'googleapis.com'),
        'flags': ['alternateLink', 'copyRequiresWriterPermission'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'url_mutations': [
            {
                # credits: https://github.com/Malfrats/xeuledoc
                'from': r'https://(docs|drive).google.com/(spreadsheets|document|presentation|drawings|file)/d/(?P<gdoc_id>[\w-]+)',
                'to': 'https://clients6.google.com/drive/v2beta/files/{gdoc_id}?fields=alternateLink%2CcopyRequiresWriterPermission%2CcreatedDate%2Cdescription%2CdriveId%2CfileSize%2CiconLink%2Cid%2Clabels(starred%2C%20trashed)%2ClastViewedByMeDate%2CmodifiedDate%2Cshared%2CteamDriveId%2CuserPermission(id%2Cname%2CemailAddress%2Cdomain%2Crole%2CadditionalRoles%2CphotoLink%2Ctype%2CwithLink)%2Cpermissions(id%2Cname%2CemailAddress%2Cdomain%2Crole%2CadditionalRoles%2CphotoLink%2Ctype%2CwithLink)%2Cparents(id)%2Ccapabilities(canMoveItemWithinDrive%2CcanMoveItemOutOfDrive%2CcanMoveItemOutOfTeamDrive%2CcanAddChildren%2CcanEdit%2CcanDownload%2CcanComment%2CcanMoveChildrenWithinDrive%2CcanRename%2CcanRemoveChildren%2CcanMoveItemIntoTeamDrive)%2Ckind&supportsTeamDrives=true&enforceSingleParent=true&key=AIzaSyC1eQ1xj69IdTMeii5r7brs3R90eck-m7k',
                'headers': {"X-Origin": "https://drive.google.com"},
            }
        ],
        'fields': {
            'created_at': lambda x: x.get('createdDate'),
            'updated_at': lambda x: x.get('modifiedDate'),
            'fake_gaia_id': lambda x: x.get('permissions')[1]['id'],
            'fullname': lambda x: x.get('permissions')[1]['name'],
            'email': lambda x: x.get('permissions')[1]['emailAddress'],
            'image': lambda x: x.get('permissions')[1]['photoLink'],
        }
    },
    'Google Document': {
        'url_hints': ('docs.google.com', 'drive.google.com'),
        'flags': ['_docs_flag_initialData'],
        'regex': r'({"docs-ails":"docs_\w+".+?});',
        'extract_json': True,
        'message': 'Auth cookies requires, add through --cookies in format "a=1;b=2"n\nTry to run twice to get result.',
        'fields': {
            'your_ls_uid': lambda x: x.get('docs-offline-lsuid'),
            'your_cpf': lambda x: x.get('docs-cpf'),
            'your_username': lambda x: x.get('docs-offline-ue') or x.get('docs-hue'),
            'viewer_uid': lambda x: x['docs-pid'],
            'org_name': lambda x: x['docs-doddn'],
            'org_domain': lambda x: x['docs-dodn'],
            'mime_type': lambda x: x.get('docs-dm'),
        }
    },
    'Google Maps contributions': {
        'url_hints': ('google.com/maps', 'maps.google.com'),
        'flags': ['/maps/preview/opensearch.xml', '<meta content="Contributions by'],
        'regex': r'"Contributions by (?P<name>.+?)",("(?P<contributions_count>\d+) Contribution|"(?P<contribution_level>.+?)")',
    },
    # Parses the /about page ytInitialData: channel metadata, social crosslinks decoded from
    # youtube.com/redirect URLs, and aboutChannelViewModel fields
    # (location/created_at/follower_count/views_count/videos_count). Social links and the
    # about panel only appear on /about — hence the url_mutation.
    'YouTube ytInitialData': {
        'url_hints': ('youtube.com', 'youtu.be'),
        'flags': ['ytInitialData', 'channelMetadataRenderer'],
        'regex': r'var ytInitialData = ({.+?});</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: {
                **x.get('metadata', {}).get('channelMetadataRenderer', {}),
                '_all_redirect_urls': _yt_redirect_urls(x),
                '_about': _yt_find_about(x),
            },
            json.dumps,
        ],
        'fields': {
            'youtube_channel_id': lambda x: x.get('externalId'),
            'fullname': lambda x: x.get('title'),
            'bio': lambda x: x.get('description'),
            'image': lambda x: (x.get('avatar', {}).get('thumbnails', [{}]) or [{}])[0].get('url'),
            'channel_url': lambda x: x.get('vanityChannelUrl') or x.get('channelUrl'),
            'keywords': lambda x: x.get('keywords'),
            'is_family_safe': lambda x: x.get('isFamilySafe'),
            'location': lambda x: (x.get('_about') or {}).get('country') or None,
            'created_at': lambda x: ((x.get('_about') or {}).get('joinedDateText') or {}).get('content', '').replace('Joined ', '') or None,
            'follower_count': lambda x: (x.get('_about') or {}).get('subscriberCountText') or None,
            'views_count': lambda x: (x.get('_about') or {}).get('viewCountText') or None,
            'videos_count': lambda x: (x.get('_about') or {}).get('videoCountText') or None,
            'facebook_id': lambda x: x.get('facebookProfileId') if x.get('facebookProfileId', '').isdigit() else None,
            'links': lambda x: json.dumps(x.get('_all_redirect_urls')) if x.get('_all_redirect_urls') else None,
            'instagram_username': lambda x: _yt_social_username(x, 'instagram.com'),
            'twitter_username': lambda x: _yt_social_username(x, 'twitter.com') or _yt_social_username(x, 'x.com'),
            'facebook_username': lambda x: _yt_social_username(x, 'facebook.com') or (x.get('facebookProfileId') if not x.get('facebookProfileId', '').isdigit() else None) or None,
            'tiktok_username': lambda x: _yt_social_username(x, 'tiktok.com'),
            'twitch_username': lambda x: _yt_social_username(x, 'twitch.tv'),
            'soundcloud_username': lambda x: _yt_social_username(x, 'soundcloud.com'),
            'pinterest_username': lambda x: _yt_social_username(x, 'pinterest.com') or _yt_social_username(x, 'pinterest.'),
            'discord_invite': lambda x: _yt_social_username(x, 'discord.gg') or _yt_social_username(x, 'discord.com/invite'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?youtube\.com/@(?P<username>[^/?#]+)$',
            'to': 'https://www.youtube.com/@{username}/about',
        }],
    },
    'Youtube Channel': {
        'url_hints': ('youtube.com', 'youtu.be'),
        'flags': ['<span itemprop="author" itemscope itemtype="http://schema.org/Person">'],
        'regex': r'itemtype="http:\/\/schema\.org\/Person"[\s\S]+?https:\/\/plus\.google\.com\/(?P<gaia_id>\d+)">[\s\S]+?itemprop="name" content="(?P<name>.+?)"'
    },
    'Bitbucket': {
        'url_hints': ('bitbucket.org', 'api.bitbucket.org'),
        'flags': ['https://api.bitbucket.org'],
        'regex': r'({.+?"section": {"profile.+?"repositories":.+?}});',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['global']['targetUser'],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x['uuid'].strip('{}'),
            'id': lambda x: x['account_id'],
            'fullname': lambda x: x['display_name'],
            'nickname': lambda x: x['nickname'],
            'location': lambda x: x['location'],
            'image': lambda x: x['links']['avatar']['href'],
            'occupation': lambda x: x['job_title'],
            'created_at': lambda x: x['created_on'],
            'is_service': lambda x: x['is_staff'],
            'is_active': lambda x: x['is_active'],
            'has_2fa_enabled': lambda x: x['has_2fa_enabled'],
        }
    },
    'Pinterest profile/board page': {
        'url_hints': ('pinterest.com', 'pinimg.com'),
        'flags': ['pinterest.com', 'unauth_profile', '"node_id":"VXNlcjo'],
        'regex': r'\\"unauth_profile\\"[\s\S]+?"data":(\{"node_id":"VXNlcjo[\s\S]+?\}),"fetching":false',
        'extract_json': True,
        'transforms': [
            json.loads,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('full_name') or None,
            'bio': lambda x: x.get('about') or None,
            'image': lambda x: x.get('image_xlarge_url') or x.get('image_medium_url') or None,
            'image_bg': lambda x: ((x.get('profile_cover') or {}).get('image_url')) or None,
            'website': lambda x: x.get('website_url') or x.get('domain_url') or None,
            'follower_count': lambda x: x.get('follower_count'),
            'following_count': lambda x: x.get('following_count'),
            'posts_count': lambda x: x.get('pin_count'),
            'board_count': lambda x: x.get('board_count'),
            'is_private': lambda x: x.get('is_private_profile'),
            'is_indexed': lambda x: x.get('indexed'),
            'is_partner': lambda x: x.get('is_partner'),
            'is_verified_merchant': lambda x: x.get('is_verified_merchant'),
            'is_website_verified': lambda x: x.get('domain_verified'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('last_pin_save_time') or None,
        }
    },
    'Reddit': {
        'url_hints': ('reddit.com', 'redditstatic.com'),
        'flags': ['https://www.redditstatic.com/'],
        'regex': r'___r = ({.+?});<\/script><script>',
        'extract_json': True,
        'transforms': [
            lambda x: json.dumps(list(json.loads(x)['users']['models'].values())[0]),
        ],
        'fields': {
            'reddit_id': lambda x: x['profileId'],
            'reddit_username': lambda x: x['username'],
            'fullname': lambda x: x['displayName'],
            'image': lambda x: x['accountIcon'],
            'is_employee': lambda x: x['isEmployee'],
            'is_nsfw': lambda x: x['isNSFW'],
            'is_mod': lambda x: x['isMod'],
            'is_following': lambda x: x['isFollowing'],
            'has_user_profile': lambda x: x['hasUserProfile'],
            'hide_from_robots': lambda x: x['hideFromRobots'],
            'created_at': lambda x: parse_datetime(x['createdUtc']),
            'total_karma': lambda x: x['karma']['total'],
            'post_karma': lambda x: x['karma']['fromPosts'],
            'comments_karma': lambda x: x['karma']['fromComments'],
            'awards_given_karma': lambda x: x['karma']['fromAwardsGiven'],
            'awards_got_karma': lambda x: x['karma']['fromAwardsReceived'],
        },
    },
    'Steam': {
        'url_hints': ('steamcommunity.com', 'steampowered.com'),
        'flags': ['store.steampowered.com', 'profile_header_bg_texture'],
        'regex': r'({"url":".+?});',
        'extract_json': True,
        'fields': {
            'steam_id': lambda x: x['steamid'],
            'nickname': lambda x: x['personaname'],
            'username': lambda x: [y for y in x['url'].split('/') if y][-1],
        }
    },
    'Steam Community Group': {
        'url_hints': ('steamcommunity.com',),
        'flags': ['steamcommunity.com', 'Steam Community :: Group ::'],
        'bs': True,
        'fields': {
            'username': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'steamcommunity\.com/groups/([^/?#"\' ]+)', str(x))),
            'fullname': lambda x: _meta_re(x, 'og:title', r'Steam Community :: Group :: (.+)$'),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Steam Addiction': {
        # TODO: добавить отображение предыдущих ников по ссылке /ajaxaliases/, например https://steamcommunity.com/profiles/76561198222448544/ajaxaliases/
        'url_hints': ('steamcommunity.com',),
        'flags': ['steamcommunity.com'],
        'regex': r'<bdi><span class="filtered_text">(?P<real_name>.+)<\/span><\/bdi>(\s*&nbsp;\s*<img class="profile_flag" src=".*">\s*(?P<country>.*)<\/div>)*',
    },
    'Stack Exchange API': {
        'url_hints': ('api.stackexchange.com', 'stackoverflow.com', 'stackexchange.com'),
        'flags': ['"items":', '"user_id":', '"account_id":', '"reputation":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: (x.get('items') or [{}])[0],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('user_id'),
            'account_id': lambda x: x.get('account_id'),
            'username': lambda x: x.get('display_name'),
            'image': lambda x: x.get('profile_image'),
            'reputation': lambda x: x.get('reputation'),
            'link': lambda x: x.get('link'),
            'created_at': lambda x: x.get('creation_date'),
        },
    },
    'Stack Overflow & similar': {
        'url_hints': ('stackoverflow.com', 'stackexchange.com', 'askubuntu.com'),
        'flags': ['StackExchange.user.init'],
        'regex': r'StackExchange\.user\.init\(\{\s*userId:\s*(?P<uid>\d+),\s*accountId:\s*(?P<stack_exchange_uid>\d+)\s*\}\)',
    },
    'SoundCloud': {
        'url_hints': ('soundcloud.com',),
        'flags': ['eventlogger.soundcloud.com'],
        'regex': r'{"hydratable":"user","data":({.+?)}];',
        'extract_json': True,
        'message': 'Run with auth cookies to get your ids.',
        'transforms': [
            json.loads,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x['id'],
            'name': lambda x: x['full_name'],
            'username': lambda x: x['username'].lstrip('@'),
            'following_count': lambda x: x['followings_count'],
            'follower_count': lambda x: x['followers_count'],
            'is_verified': lambda x: x['verified'],
            'image': lambda x: x['avatar_url'],
            'location': lambda x: x['city'],
            'country_code': lambda x: x['country_code'],
            'bio': lambda x: x['description'],
            'created_at': lambda x: x['created_at'],
            'updated_at': lambda x: x.get('last_modified'),
            'comments_count': lambda x: x.get('comments_count'),
            'likes_count': lambda x: x.get('likes_count')
        }
    },
    'TikTok': {
        # Modern web: __UNIVERSAL_DATA_FOR_REHYDRATION__ (SIGI_STATE is absent on current pages)
        'url_hints': ('tiktok.com', 'tiktokcdn.com'),
        'flags': ['__UNIVERSAL_DATA_FOR_REHYDRATION__', '"secUid"'],
        'regex': r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>([\s\S]*?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['__DEFAULT_SCOPE__']['webapp.user-detail']['userInfo'],
            lambda x: {**x['user'], **x['stats']},
            json.dumps,
        ],
        'fields': {
            'tiktok_id': lambda x: x['id'],
            'tiktok_username': lambda x: x['uniqueId'],
            'fullname': lambda x: x['nickname'],
            'bio': lambda x: x['signature'],
            'image': lambda x: x.get('avatarMedium') or x.get('avatarLarger'),
            'is_verified': lambda x: x['verified'],
            'is_secret': lambda x: x['secret'],
            'sec_uid': lambda x: x['secUid'],
            'following_count': lambda x: x['followingCount'],
            'follower_count': lambda x: x['followerCount'],
            'heart_count': lambda x: x.get('heartCount', x.get('heart')),
            'video_count': lambda x: x['videoCount'],
            'digg_count': lambda x: x['diggCount'],
        }
    },
    'TikTok (legacy SIGI_STATE)': {
        'url_hints': ('tiktok.com', 'tiktokcdn.com'),
        'flags': ['tiktokcdn.com', 'SIGI_STATE'],
        'regex': r'<script id="SIGI_STATE"[^>]+>(.+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: {**x['UserModule']['users'].get(x['UserPage']['uniqueId'], {}),
                       **x['UserModule']['stats'].get(x['UserPage']['uniqueId'], {})},
            json.dumps,
        ],
        'fields': {
            'tiktok_id': lambda x: x['id'],
            'tiktok_username': lambda x: x['uniqueId'],
            'fullname': lambda x: x['nickname'],
            'bio': lambda x: x['signature'],
            'image': lambda x: x['avatarMedium'],
            'is_verified': lambda x: x['verified'],
            'is_secret': lambda x: x['secret'],
            'sec_uid': lambda x: x['secUid'],
            'following_count': lambda x: x['followingCount'],
            'follower_count': lambda x: x['followerCount'],
            'heart_count': lambda x: x['heartCount'],
            'video_count': lambda x: x['videoCount'],
            'digg_count': lambda x: x['diggCount'],
        }
    },
    'Picsart API': {
        # API may serialize JSON with or without spaces; these keys appear in success payloads
        'url_hints': ('picsart.com', 'api.picsart.com'),
        'flags': ['remix_score', 'dashboard_visibility'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(?:www\.)?picsart\.com/u/(?P<username>[^/]+)/?',
                'to': 'https://api.picsart.com/users/show/{username}.json',
            }
        ],
        'fields': {
            'picsart_id': lambda x: x.get('id'),
            'picsart_username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name'),
            'image': lambda x: x.get('photo'),
            'bio': lambda x: x.get('status_message'),
            'follower_count': lambda x: x.get('followers_count'),
            'following_count': lambda x: x.get('following_count'),
            'likes_count': lambda x: x.get('likes_count'),
            'photos_count': lambda x: x.get('photos_count'),
            'is_verified': lambda x: x.get('is_verified'),
            'facebook_uid': lambda x: m.group(1) if x.get('photo') and (m := re.search(r'graph\.facebook\.com/(\d+)/picture', x.get('photo', ''))) else None,
        }
    },
    'VC.ru': {
        'url_hints': ('vc.ru',),
        'flags': ['property="og:site_name" content="vc.ru"', '"subsite":{"id"'],
        'regex': r'({"module.page":{.+});',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x['module.page']['subsite']['id'],
            'name': lambda x: x['module.page']['subsite']['name'],
            'username': lambda x: x['module.page']['subsite']['url'].split('/')[-1],
        }
    },
    'LiveJournal': {
        'url_hints': ('livejournal.com',),
        'flags': ['Site.journal'],
        'regex': r'Site.journal = ({.+?});',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x['id'],
            'is_paid': lambda x: x['is_paid'],
            'is_news': lambda x: x['is_news'],
            'is_identity': lambda x: x['is_identity'],
            'is_medius': lambda x: x['is_medius'],
            'is_permanent': lambda x: x['is_permanent'],
            'is_community': lambda x: x['is_community'],
            'is_personal': lambda x: x['is_personal'],
            'is_suspended': lambda x: x['is_suspended'],
            'is_bad_content': lambda x: x['is_bad_content'],
            'username': lambda x: x['username'],
            'name': lambda x: x['display_username'],
        }
    },
    'MySpace': {
        'url_hints': ('myspace.com',),
        'flags': ['myspacecdn.com'],
        'regex': r'context = ({.+?});',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x['displayProfileId'],
            'username': lambda x: x['filterStreamUrl'].split('/')[2],
        }
    },
    'Keybase API': {
        'url_hints': ('keybase.io',),
        'flags': ['{"status":{"code":0,"name":"OK"},"them":'],
        'regex': r'^(.+?"them":\[{.+?}\]})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x['them'][0]['id'],
            'username': lambda x: x['them'][0]['basics']['username'],
            'name': lambda x: x['them'][0].get('profile', {}).get('full_name'),
            'location': lambda x: x['them'][0].get('profile', {}).get('location'),
            'bio': lambda x: x['them'][0].get('profile', {}).get('bio'),
            'twitter_username': lambda x: x['them'][0]['proofs_summary']['by_presentation_group'].get('twitter', [{}])[
                0].get('nametag'),
            'github_username': lambda x: x['them'][0]['proofs_summary']['by_presentation_group'].get('github', [{}])[
                0].get('nametag'),
            'reddit_username': lambda x: x['them'][0]['proofs_summary']['by_presentation_group'].get('reddit', [{}])[
                0].get('nametag'),
            'hackernews_username': lambda x:
            x['them'][0]['proofs_summary']['by_presentation_group'].get('hackernews', [{}])[0].get('nametag'),
        }
    },
    'Wikimapia': {
        'url_hints': ('wikimapia.org',),
        'flags': ['src="/js/linkrouter.js', 'container-fluid inner-page'],
        'regex': r'<tr class="current">[\s\S]{10,100}a href="\/user\/(?P<wikimapia_uid>\d+)">\n\s+.{10,}\n\s+<strong>(?P<username>.+?)<\/strong>[\s\S]{50,200}<\/tr>',
    },
    # unactual
    'Vimeo HTML': {
        'url_hints': ('vimeo.com', 'vimeocdn.com'),
        'flags': ['ProfilePage', 'vimeo://app.vimeo.com/users/', 'vimeocdn.com'],
        'regex': r'<script type="application/ld\+json">\s*(\[\{[\s\S]*?\}\])\s*</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x[0] if isinstance(x, list) else x,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x['mainEntity'].get('identifier'),
            'username': lambda x: x['mainEntity'].get('alternateName'),
            'fullname': lambda x: x['mainEntity'].get('name'),
            'bio': lambda x: html.unescape(x['mainEntity'].get('description', '') or '') or None,
            'image': lambda x: x['mainEntity'].get('image') or None,
            'created_at': lambda x: x.get('dateCreated'),
            'updated_at': lambda x: x.get('dateModified'),
            'follower_count': lambda x: (x['mainEntity'].get('interactionStatistic') or {}).get('userInteractionCount'),
            'videos_count': lambda x: (x['mainEntity'].get('agentInteractionStatistic') or {}).get('userInteractionCount'),
            'links': lambda x: ', '.join(
                link for link in (x['mainEntity'].get('sameAs') or [])
                if not link.startswith('https://vimeo.com/')
            ) or None,
            'twitter_url': lambda x: next(
                (link for link in (x['mainEntity'].get('sameAs') or [])
                 if 'twitter.com' in link or 'x.com' in link),
                None,
            ),
            'instagram_url': lambda x: next(
                (link for link in (x['mainEntity'].get('sameAs') or [])
                 if 'instagram.com' in link),
                None,
            ),
            'facebook_url': lambda x: next(
                (link for link in (x['mainEntity'].get('sameAs') or [])
                 if 'facebook.com' in link),
                None,
            ),
            'youtube_url': lambda x: next(
                (link for link in (x['mainEntity'].get('sameAs') or [])
                 if 'youtube.com' in link),
                None,
            ),
            'tiktok_url': lambda x: next(
                (link for link in (x['mainEntity'].get('sameAs') or [])
                 if 'tiktok.com' in link),
                None,
            ),
            'linkedin_url': lambda x: next(
                (link for link in (x['mainEntity'].get('sameAs') or [])
                 if 'linkedin.com' in link),
                None,
            ),
        }
    },
    'Vimeo GraphQL API': {
        'url_hints': ('vimeo.com', 'api.vimeo.com'),
        'flags': ['{\n    "uri": "/users/'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x['uri'].split('/')[-1],
            'gender': lambda x: x['gender'],
            'image': lambda x: x['pictures'].get('sizes', [{'link': ''}])[-1]['link'],
            'bio': lambda x: x.get('bio'),
            'location': lambda x: x['location_details'].get('formatted_address'),
            'username': lambda x: x['name'],
            'is_verified': lambda x: x['verified'],
            'skills': lambda x: ','.join(x['skills']),
            'created_at': lambda x: x['created_time'],
            'videos': lambda x: x['metadata']['public_videos']['total'],
            'is_looking_for_job': lambda x: x['available_for_hire'],
            'is_working_remotely': lambda x: x['can_work_remotely'],
        }
    },
    'DeviantArt': {
        'url_hints': ('deviantart.com',),
        'flags': ['window.deviantART = '],
        # Capture from `{"username":"...","country...` greedily — previous
        # `legacyTextEditUrl.+?})` terminator stopped at the first `})` and
        # broke for users whose object had extra fields after that key
        # (e.g. `isNewDeviant`). raw_decode below trims trailing garbage.
        'regex': r'({\\"username\\":\\"[^"]+\\",\\"country[\s\S]+)',
        'extract_json': True,
        'transforms': [
            lambda x: x.replace('\\"', '"'),
            lambda x: x.replace('\\\\"', '\''),
            lambda x: x.replace('\\\\u002F', '/'),
            lambda x: x.replace("\\'", "'"),
            # Trim to the first complete JSON object (the user record);
            # raw_decode finds the matching closing brace regardless of
            # whatever HTML/JS tail the regex pulled in after it.
            lambda x: json.dumps(json.JSONDecoder().raw_decode(x)[0]),
        ],
        'fields': {
            'country': lambda x: x['country'],
            'created_at': lambda x: parse_datetime(x['deviantFor']),
            'gender': lambda x: x['gender'],
            'username': lambda x: x['username'],
            'twitter_username': lambda x: x['twitterUsername'],
            'website': lambda x: x['website'],
            'links': lambda x: [y['value'] for y in x['socialLinks']],
            'tagline': lambda x: x['tagline'],
            'image': lambda x: x['devidDeviation']['author']['usericon'],
            'bio': lambda x: x['textContent']['excerpt'],
        }
    },
    'mssg.me': {
        'url_hints': ('mssg.me',),
        'flags': ['content="https://mssg.me/'],
        'regex': r'window.INITIAL_DATA = (.*);[\s\S]*window.LOCALES',
        'extract_json': True,
        'fields': {
            'fullname': lambda x: x['card']['profile']['fullname'],
            'bio': lambda x: x['card']['profile']['category'],
            'messengers': lambda x: [y.get('messenger') for y in x['card']['messengers']],
            'messenger_values': lambda x: [y.get('name') for y in x['card']['messengers']],
        }
    },
    'Telegram': {
        'url_hints': ('t.me',),
        'flags': ['tgme_page_title'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('div', {'class': 'tgme_page_title'}).find('span').text,
            'image': lambda x: x.find('img', {'class': 'tgme_page_photo_image'}).get('src'),
            'bio': lambda x: x.find('div', {'class': 'tgme_page_description'}).get_text(separator='\n'),
        }
    },
    'BuzzFeed': {
        'url_hints': ('buzzfeed.com',),
        'flags': ['buzzfeed.com', '__NEXT_DATA__'],
        'regex': r'id="__NEXT_DATA__" type="application\/json">(.+?)<\/script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['props']['pageProps'],
            json.dumps,
        ],
        'fields': {
            'uuid': lambda x: x['user_uuid'],
            'id': lambda x: x['user']['id'],
            'fullname': lambda x: x['user']['displayName'],
            'username': lambda x: x['user']['username'],
            'bio': lambda x: x['user']['bio'],
            'posts_count': lambda x: x['buzz_count'],
            'created_at': lambda x: parse_datetime(x['user']['memberSince']),
            'is_community_user': lambda x: x['user']['isCommunityUser'],
            'is_deleted': lambda x: x['user']['deleted'],
            'social_links': lambda x: [y.get('url') for y in x['user']['social']],
            'image': lambda x: 'https://img.buzzfeed.com/buzzfeed-static' + x['user']['image'],
            'image_bg': lambda x: 'https://img.buzzfeed.com/buzzfeed-static' + x['user']['headerImage'],
        }
    },
    'Linktree': {
        'url_hints': ('linktr.ee',),
        'flags': ['linktr.ee', '__NEXT_DATA__'],
        'regex': r'id="__NEXT_DATA__" type="application\/json"[^>]*>(.+?)<\/script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['props']['pageProps'],
            json.dumps,
        ],
        'fields': {
            'id': lambda x: x.get('account', {}).get('id'),
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('profilePictureUrl'),
            'is_active': lambda x: x.get('account', {}).get('isActive'),
            'is_verified': lambda x: x.get('isProfileVerified'),
            'facebook_pixel_id': lambda x: x.get('account', {}).get('facebookPixelId'),
            'google_analytics_id': lambda x: x.get('account', {}).get('googleAnalyticsId'),
            'is_email_verified': lambda x: x.get('account', {}).get('owner', {}).get('isEmailVerified'),
            'bio': lambda x: x.get('description'),
            'tier': lambda x: x.get('account', {}).get('tier'),
            'social_links': lambda x: {(s['type'].lower() if not s['type'].startswith('EMAIL') else 'email'): s['url']
                                       for s in x.get('socialLinks', [])},
            'links': lambda x: [y.get('url') for y in x.get('account', {}).get('links', [])],
        }
    },
    'Twitch': {
        'url_hints': ('twitch.tv', 'twitchcdn.net'),
        'flags': ['crossorigin="anonymous" href="https://gql.twitch.tv/gql"'],
        'regex': r'id="__NEXT_DATA__" type="application\/json">(.+?)<\/script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['props']['relayQueryRecords'],
            lambda x: [v for k, v in x.items() if k.startswith('User') or k.endswith('followers')],
            lambda x: dict(list(x[-1].items()) + list(x[0].items())),
            json.dumps,
        ],
        'fields': {
            'id': lambda x: x.get('id').split('{')[-1],
            # 'views_count': lambda x: x.get('profileViewCount'),
            'username': lambda x: x.get('login'),
            'bio': lambda x: x.get('description'),
            'fullname': lambda x: x.get('displayName'),
            'image': lambda x: x.get('profileImageURL(width:150)'),
            'likes_count': lambda x: x.get('totalCount'),
            'image_bg': lambda x: x.get('bannerImageURL'),
        },
    },
    'vBulletinEngine': {
        'flags': ['vBulletin'],
        'bs': True,
        'fields': {
            'uid': _vbulletin_uid,
            'username': _vbulletin_username,
            'image': lambda x: x.find('span', {'class': 'avatarcontainer'}).find('img').get('src'),
            'role': _vbulletin_title,
            'posts_count': _vbulletin_posts,
            'created_at': lambda x: _vbulletin_dates(x)[0],
            'latest_activity_at': lambda x: _vbulletin_dates(x)[1],
        }
    },
    'Tumblr (default theme)': {
        'url_hints': ('tumblr.com',),
        'flags': ['https://assets.tumblr.com'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('h1', {'class': 'blog-title'}).find('a').text,
            'title': lambda x: x.find('div', {'class': 'title-group'}).find('span',
                                                                            {'class': 'description'}).text.strip(),
            'image': lambda x: x.find('a', {'class': 'user-avatar'}).find('img').get('src'),
            'image_bg': lambda x: x.find('a', {'class': 'header-image'}).get('data-bg-image'),
            'links': lambda x: [enrich_link(a.find('a').get('href')) for a in
                                x.find('div', {'class': 'nav-wrapper'}).find_all('li',
                                                                                 {'class': 'nav-item nav-item--page'})],
        }
    },
    '1x.com': {
        'url_hints': ('1x.com',),
        'flags': ['content="https://www.1x.com/'],
        'bs': True,
        'fields': {
            'fullname': lambda x:
            x.find('div', {'class': 'coveroverlay'}).find('td', {'valign': 'bottom'}).find('div').contents[0],
            'image': lambda x: 'https://1x.com/' + x.find('img', {'class': 'member_profilepic'}).get('src', ''),
        }
    },
    'Last.fm': {
        'url_hints': ('last.fm',),
        'flags': ['Music Profile | Last.fm</title>'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('span', {'class': 'header-title-display-name'}).contents[0].strip(),
            'bio': lambda x: x.find('span', {'class': 'header-scrobble-since'}).contents[0].strip(),
            'image': lambda x: x.find('span', {'class': 'avatar'}).find('img').get('src', ''),
            'created_at': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'(\d{4})', x.find('span', {'class': 'header-scrobble-since'}).text)) if x.find('span', {'class': 'header-scrobble-since'}) else None,
        }
    },
    'Ask.fm': {
        'url_hints': ('ask.fm',),
        'flags': [' | ASKfm</title>'],
        'bs': True,
        'fields': {
            'username': lambda x: x.find('form', {'id': 'profileAnswersForm'}).get('action', '').split('/')[-2],
            'fullname': lambda x: x.find('span', {'class': 'userName'}).contents[0],
            'posts_count': lambda x: x.find('div', {'class': 'profileTabAnswerCount'}).contents[0],
            'likes_count': lambda x: x.find('div', {'class': 'profileTabLikeCount'}).contents[0],
            'image': lambda x:
            x.find('a', {'class': 'userAvatar-big'}).get('style').replace('background-image:url(', '').rstrip(
                ')').split(';')[1],
            'location': lambda x: x.find('div', {'class': 'icon-location'}).contents[0],
        }
    },
    'Launchpad': {
        'url_hints': ('launchpad.net',),
        'flags': ['in Launchpad</title>'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('h2', {'id': 'watermark-heading'}).find('a').contents[0],
            'username': lambda x: x.find('dl', {'id': 'launchpad-id'}).find('dd').contents[0],
            'languages': lambda x: x.find('dl', {'id': 'languages'}).find('dd').contents[0].strip(),
            'karma': lambda x: x.find('a', {'id': 'karma-total'}).contents[0],
            'created_at': lambda x: x.find('dd', {'id': 'member-since'}).contents[0],
            'timezone': lambda x: re.sub(r'\s+', ' ',
                                         x.find('dl', {'id': 'timezone'}).find('dd').contents[0] or '').strip(),
            'openpgp_key': lambda x: x.find('dl', {'id': 'pgp-keys'}).find('dd').find('span').text.strip()
        }
    },
    'Xakep.ru': {
        'url_hints': ('xakep.ru',),
        'flags': ['https://xakep.ru/author/'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('div', {'class': 'authorBlock-header'}).find('h4').contents[0],
            'image': lambda x: x.find('div', {'class': 'authorBlock-avatar'}).find('img').get('src', ''),
            'bio': lambda x: '\n'.join(x.find('p', {'class': 'authorBlock-header-bio'}).contents),
            'links': lambda x: [a.get('href') for a in x.find('div', {'class': 'authorBlock-meta'}).findAll('a')],
            'created_at': lambda x: extract_digits(
                x.find('div', {'class': 'authorBlock-header'}).find('h6').contents[0]),
        }
    },
    'Tproger.ru': {
        'url_hints': ('tproger.ru',),
        'flags': ['<meta property="og:url" content="https://tproger.ru/author/'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('h1', {'class': 'author-main__header'}).contents[0],
            'image': lambda x: x.find('div', {'class': 'author-main'}).find('img').get('data-src', ''),
        }
    },
    'Jsfiddle.net': {
        'url_hints': ('jsfiddle.net',),
        'flags': ['<meta name="author" edit="JSFiddle">'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('div', {'class': 'profileDetails'}).find('a').contents[0].strip(),
            'company': lambda x: x.find('div', {'class': 'profileDetails'}).find('div', {'class': 'company'}).contents[
                0].strip(),
            'links': lambda x: [a.get('href') for a in x.find('div', {'class': 'userDetails'}).findAll('a')],
            'image': lambda x: x.find('div', {'class': 'avatar'}).find('img').get('src', ''),
        }
    },
    'Disqus API': {
        'url_hints': ('disqus.com',),
        'flags': ['https://disqus.com/api/users/'],
        'regex': r'^([\s\S]+)$',
        'url_mutations': [
            {
                'from': r'https?://disqus.com/by/(?P<username>[^/]+)/?',
                'to': 'https://disqus.com/api/3.0/users/details?user=username:{username}&attach=userFlaggedUser&api_key=E8Uh5l5fHZ6gD8U3KycjAIAk46f68Zw7C6eW8WSjZvCLXebZ7p0r1yrYDrLilk2F',
            }
        ],
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['response'],
            json.dumps,
        ],
        'fields': {
            'id': lambda x: x['id'],
            'fullname': lambda x: x['name'],
            'disqus_username': lambda x: x['username'],
            'bio': lambda x: x['about'],
            'reputation': lambda x: x['reputation'],
            'reputation_label': lambda x: x['reputationLabel'],
            'following_count': lambda x: x['numFollowers'],
            'follower_count': lambda x: x['numFollowing'],
            'location': lambda x: x['location'],
            'is_power_contributor': lambda x: x['isPowerContributor'],
            'is_anonymous': lambda x: x['isAnonymous'],
            'created_at': lambda x: x['joinedAt'],
            'upvotes_count': lambda x: x['numLikesReceived'],
            'website': lambda x: x['url'],
            'forums_count': lambda x: x['numForumsFollowing'],
            'image': lambda x: x['avatar']['large']['permalink'],
            'is_trackers_disabled': lambda x: x['response'],
            'forums_following_count': lambda x: x['numForumsFollowing'],
            'is_private': lambda x: x['isPrivate'],
            'comments_count': lambda x: x['numPosts'],
        }
    },
    'uCoz-like profile page': {
        'url_hints': ('ucoz.',),
        'flags': ['UCOZ-JS-DATA'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('div', string='Имя:').next_sibling.split('[')[0].strip(),
            'url': lambda x: get_ucoz_userlink(x.find('div', string='Пользователь:')),
            'image': lambda x: get_ucoz_image(x),
            'gender': lambda x: x.find('div', string='Имя:').next_sibling.split(' ')[-2],
            'created_at': lambda x: x.find('div', string='Дата регистрации:').next_sibling.strip(),
            'latest_activity_at': lambda x: x.find('div', string='Дата входа:').next_sibling.strip(),
            'link': lambda x: get_ucoz_uid_node(x).parent.get('href'),
            'uidme_uguid': lambda x: get_ucoz_uid_node(x).parent.get('href', '').split('/')[-1],
            'location': lambda x: x.find('div', string='Место проживания:').next_sibling.strip(),
            'country': lambda x: x.find('div', string='Страна:').next_sibling.strip(),
            'city': lambda x: x.find('div', string='Город:').next_sibling.strip(),
            'state': lambda x: x.find('div', string='Штат:').next_sibling.strip(),
            'email': lambda x: get_ucoz_email(x.find('div', string='E-mail:').next_sibling.strip()),
            'birthday': lambda x: x.find('div', string='Дата рождения:').next_sibling.split('[')[0].strip(),
        },
    },
    'uID.me': {
        'url_hints': ('uid.me',),
        'flags': [' - uID.me</title>'],
        'bs': True,
        'fields': {
            'username': lambda x: x.find('title').contents[0].split(' ')[0],
            'image': lambda x: 'https://uid.me' + x.find('img', {'id': 'profile_picture'}).get('src'),
            'headline': lambda x: x.find('h2', {'id': 'profile_headline'}).contents[0].strip(),
            'bio': lambda x: x.find('div', {'id': 'profile_bio'}).contents[0].strip(),
            'contacts': lambda x: [a.contents[0] for a in x.find('div', {'id': 'profile_contacts'}).find_all('a')],
            'email': lambda x: x.find('a', {'id': 'user-email'}).contents[0],
            'phone': lambda x: x.find('span', {'id': 'profile-phone'}).contents[0],
            'skype': lambda x: x.find('span', {'id': 'profile-skype'}).contents[0],
            'location': lambda x: ','.join(
                [a.contents[0] for a in x.find('ul', {'id': 'profile_places'}).find_all('a')]),
            'links': lambda x: [a.get('href') for a in x.find('div', {'id': 'list_my-sites'}).find_all('a')] or None,
        },
    },
    'tapd': {
        'url_hints': ('tapd.co',),
        'flags': ['{"_id"', 'userDetails":{"', '"sid":"'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://tapd.co/(?P<username>[^/]+).*',
                'to': 'https://tapd.co/api/user/getPublicProfile/{username}',
            }
        ],
        'fields': {
            'fullname': lambda x: x['name'],
            'username': lambda x: x['userDetails']['username'],
            'bio': lambda x: x['bio'],
            'views_count': lambda x: x['count'],
            'image': lambda x: 'https://distro.tapd.co/' + x['header']['picture'],
            'links': lambda x: [l['url'].strip() for l in x['links']],
        }
    },
    'freelancer.com': {
        'url_hints': ('freelancer.com',),
        'flags': ['{"status":"success","result":{"users":{'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(www.)?freelancer\.com/u/(?P<username>[^/]+).*',
                'to': 'https://www.freelancer.com/api/users/0.1/users?usernames%5B%5D={username}&compact=true',
            }
        ],
        'transforms': [
            json.loads,
            lambda x: list(x['result']['users'].values())[0],
            json.dumps,
        ],
        'fields': {
            'id': lambda x: x['id'],
            'nickname': lambda x: x['display_name'],
            'username': lambda x: x['username'],
            'fullname': lambda x: x['public_name'],
            'company': lambda x: x['company'],
            'company_founder_id': lambda x: x['corporate']['founder_id'],
            'role': lambda x: x['role'],
            'location': lambda x: x['location']['city'] + ', ' + x['location']['country']['name'],
            'created_at': lambda x: parse_datetime(x['registration_date']),
        }
    },
    'Yelp': {
        'url_hints': ('yelp.com',),
        'flags': ['yelp.www.init.user_details'],
        'bs': True,
        'fields': {
            # Lambda function to extract Yelp user ID from the meta tag with property 'og:url'
            'yelp_userid': lambda x: x.find('meta', {'property': 'og:url'}).get('content').split('=')[-1],

            # Lambda function to extract the user's full name from a span with itemprop 'name'
            'fullname': lambda x: x.find('h2', {'class': 'css-rlqqlq'}).text,

            # Lambda function to extract the user's location from a span with itemprop 'address'
            'location': lambda x: x.find('p', {'class': 'css-147vps'}).text,

            # Lambda function to extract the user's image URL from an img tag with itemprop 'image'
            'image': lambda x: x.find('img', {'class': 'css-1pz4y59'}).get('src'),

        }
    },
    'Trello API': {
        'url_hints': ('trello.com',),
        'flags': ['"aaId"', '"trophies":'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'fields': {
            'id': lambda x: x['id'],
            'username': lambda x: x['username'],
            'fullname': lambda x: x['fullName'],
            'email': lambda x: x['email'],
            'image': lambda x: x['avatarUrl'] + '/170.png',
            'bio': lambda x: x['bio'],
            'type': lambda x: x['memberType'],
            'gravatar_email_md5_hash': lambda x: x['gravatarHash'],
            'is_verified': lambda x: x['confirmed'],
        }
    },
    'Weibo API': {
        'url_hints': ('weibo.com',),
        'flags': ['"ok":1', '"data":{"user"'],
        'regex': r'^(.+)$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://weibo.com/(?P<username>[^/u][^/]*)/?$',
                'to': 'https://weibo.com/ajax/profile/info?custom={username}',
            },
            {
                'from': r'https?://weibo.com/u/(?P<uid>\d+)/?$',
                'to': 'https://weibo.com/ajax/profile/info?uid={uid}',
            },
        ],
        'fields': {
            'weibo_id': lambda x: x['data']['user']['idstr'],
            'username': lambda x: x['data']['user'].get('domain'),
            'fullname': lambda x: x['data']['user']['screen_name'],
            'bio': lambda x: x['data']['user'].get('description'),
            'image': lambda x: x['data']['user'].get('avatar_hd'),
            'gender': lambda x: x['data']['user'].get('gender'),
            'location': lambda x: x['data']['user'].get('location'),
            'verified': lambda x: x['data']['user'].get('verified'),
            'verified_reason': lambda x: x['data']['user'].get('verified_reason'),
            'follower_count': lambda x: x['data']['user'].get('followers_count'),
            'following_count': lambda x: x['data']['user'].get('friends_count'),
            'statuses_count': lambda x: x['data']['user'].get('statuses_count'),
        }
    },
    # TODO
    'Weibo': {
        'url_hints': ('weibo.com',),
        'flags': ['$CONFIG = {"showAriaEntrance'],
        'regex': r'aria-label',
        'transforms': [
            lambda x: re.split('[\r\n]', x),
            lambda x: [r.split("'") for r in x if r],
            lambda x: {r[1]: r[-2] for r in x},
        ],
        'fields': {
            'weibo_id': lambda x: x['oid'],
            'fullname': lambda x: x['onick'],
            'nickname': lambda x: x['nick'],
            'image': lambda x: x['avatar_large'],
            'gender': lambda x: x['sex'],
            'language': lambda x: x['lang'],
        }
    },
    'ICQ': {
        'url_hints': ('icq.com',),
        'flags': ['a href="//icq.com/app" class="icq-prompt__banner-link"'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find('h2', {'class': 'icq-profile__name'}).contents[0],
            'username': lambda x: x.find('p', {'class': 'icq-profile__subtitle'}).contents[0].strip('\n\t@'),
            'bio': lambda x: x.find('p', {'class': 'icq-profile__description box'}).contents[0].strip('\n\t'),
            'image': lambda x: x.find('meta', {'itemprop': 'image'}).get("content"),
        }
    },
    'Pastebin': {
        'url_hints': ('pastebin.com',),
        'flags': ['src="/themes/pastebin/js/'],
        'bs': True,
        'fields': {
            'image': lambda x: 'https://pastebin.com' + x.find('div', {'class': 'user-icon'}).find('img').get('src'),
            'website': lambda x: x.find('a', {'class': 'web'}).get('href'),
            'location': lambda x: x.find('span', {'class': 'location'}).contents[0],
            'views_count': lambda x: x.find('span', {'class': 'views'}).contents[0].replace(',', ''),
            'all_views_count': lambda x: x.find('span', {'class': 'views -all'}).contents[0].replace(',', ''),
            'created_at': lambda x: x.find('span', {'class': 'date-text'}).get("title"),
        }
    },
    'Periscope': {
        'url_hints': ('periscope.tv', 'pscp.tv'),
        'flags': ['canonicalPeriscopeUrl', 'pscp://user/', 'property="og:site_name" content="Periscope"/>'],
        'regex': r'data-store="(.*)"><div id="PageView"',
        'extract_json': True,
        'transforms': [
            lambda x: x.replace('&quot;', '"'),
            json.loads,
            lambda x: list(x['UserCache']['users'].values())[0]['user'],
            json.dumps,
        ],
        'fields': {
            'id': lambda x: x['id'],
            'created_at': lambda x: x['created_at'],
            'periscope_username': lambda x: x['username'],
            'fullname': lambda x: x['display_name'],
            'bio': lambda x: x['description'],
            'follower_count': lambda x: x['n_followers'],
            'following_count': lambda x: x['n_following'],
            'hearts_count': lambda x: x['n_hearts'],
            'broadcasts_count': lambda x: x.get('n_broadcasts'),
            'is_beta_user': lambda x: x['is_beta_user'],
            'is_employee': lambda x: x['is_employee'],
            'is_verified': lambda x: x['isVerified'],
            'is_twitter_verified': lambda x: x['is_twitter_verified'],
            'twitter_uid': lambda x: x.get('twitterUserId'),
            'twitter_screen_name': lambda x: x.get('twitter_screen_name'),
            'image': lambda x: x['profile_image_urls'][0]['url'],
        }
    },
    'Imgur API': {
        'url_hints': ('imgur.com', 'api.imgur.com'),
        'flags': ['"reputation_count"', '"reputation_name"'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://imgur.com/user/(?P<username>[^/]+)',
                'to': 'https://api.imgur.com/account/v1/accounts/{username}?client_id=546c25a59c58ad7',
            }
        ],
        'fields': {
            'id': lambda x: x['id'],
            'imgur_username': lambda x: x['username'],
            'bio': lambda x: x['bio'],
            'reputation_count': lambda x: x['reputation_count'],
            'reputation_name': lambda x: x['reputation_name'],
            'image': lambda x: x['avatar_url'],
            # Stable direct avatar URL (GET returns image/png); complements CDN avatar_url from API
            'imgur_profile_avatar_url': lambda x: imgur_profile_avatar_url(x.get('username')),
            'created_at': lambda x: x['created_at'],
        }
    },
    'PayPal': {
        'url_hints': ('paypal.com', 'paypal.me'),
        'flags': ["indexOf('qa.paypal.com')", 'PayPalSansSmall-Regular'],
        'regex': r'application/json" id="client-data">(.*)</script><script type="application/json" id="l10n-content">',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['recipientSlugDetails']['slugDetails'],
            json.dumps,
        ],
        'fields': {
            'fullname': lambda x: x['userInfo']['displayName'],
            'alternative_fullname': lambda x: x['userInfo'].get('alternateFullName'),
            'username': lambda x: x['paypalmeSlugName'],
            'payerId': lambda x: x['payerId'],
            'address': lambda x: x['userInfo']['displayAddress'],
            'isProfileStatusActive': lambda x: x['isProfileStatusActive'],
            'primaryCurrencyCode': lambda x: x['userInfo']['primaryCurrencyCode'],
            'image': lambda x: x['userInfo']['profilePhotoUrl'],
        }
    },
    'Tinder': {
        'url_hints': ('tinder.com',),
        'flags': ['<html id="Tinder"', 'content="tinder:'],
        'regex': r'window.__data=(.*);</script><script>window.__intlData=JSON.parse',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['webProfile'],
            json.dumps,
        ],
        'fields': {
            'tinder_username': lambda x: x['username'],
            'birth_date': lambda x: x['user']['birth_date'],
            'id': lambda x: x['user']['_id'],
            'badges_list': lambda x: [badge['type'] for badge in x['user']['badges']],
            'company': lambda x: x['user'].get('jobs')[0]['company']['name'],
            'position_held': lambda x: x['user'].get('jobs')[0]['title']['name'],
            'fullname': lambda x: x['user']['name'],
            'image': lambda x: x['user']['photos'][0]['url'],
            'images': lambda x: [photo['url'] for photo in x['user']['photos']],
            'education': lambda x: [school['name'] for school in x['user']['schools']],

        }
    },
    'ifunny.co': {
        'url_hints': ('ifunny.co',),
        'flags': ['window.__INITIAL_STATE__', '"nick":'],
        'regex': r'window.__INITIAL_STATE__=(.+?);',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['user']['data'],
            json.dumps,
        ],
        'fields': {
            'id': lambda x: x['id'],
            'username': lambda x: x['nick'],
            'bio': lambda x: x['about'],
            'image': lambda x: x['avatar']['url'],
            'follower_count': lambda x: x['num']['subscriptions'],
            'following_count': lambda x: x['num']['subscribers'],
            'posts_count': lambda x: x['num']['total_posts'],
            'created_count': lambda x: x['num']['created'],
            'featured_count': lambda x: x['num']['featured'],
            'smile_count': lambda x: x['num']['total_smiles'],
            'achievement_count': lambda x: x['num']['achievements'],
            'is_verified': lambda x: x['isVerified'],
        }
    },
    'Wattpad API': {
        'url_hints': ('wattpad.com',),
        'flags': ['{"username":"', '"allowCrawler"'],
        'regex': r'^({"username":"(.+)})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(www.|a.)?wattpad.com/user/(?P<username>[^/]+).*',
                'to': 'https://www.wattpad.com/api/v3/users/{username}',
            }
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('avatar'),
            'image_bg': lambda x: x.get('backgroundUrl'),
            'fullname': lambda x: x.get('name'),
            'description': lambda x: x.get('description'),
            'status': lambda x: x.get('status'),
            'gender': lambda x: x.get('gender'),
            'locale': lambda x: x.get('locale'),
            'created_at': lambda x: x.get('createDate'),
            'updated_at': lambda x: x.get('modifyDate'),
            'location': lambda x: x.get('location'),
            'isPrivate': lambda x: x.get('isPrivate'),
            'is_verified': lambda x: x.get('verified'),
            'verified_email': lambda x: x.get('verified_email'),
            'ambassador': lambda x: x.get('ambassador'),
            'isMuted': lambda x: x.get('isMuted'),
            'allowCrawler': lambda x: x.get('allowCrawler'),
            'follower_count': lambda x: x.get('numFollowers'),
            'following_count': lambda x: x.get('numFollowing'),
            'facebook': lambda x: 'https://www.facebook.com/' + x.get('facebook') if x.get('facebook') else None,
            'twitter': lambda x: 'https://twitter.com/' + x.get('twitter') if x.get('twitter') else None,
            'website': lambda x: x.get('website'),
            'lulu': lambda x: x.get('lulu'),
            'smashwords': lambda x: x.get('smashwords'),
            'bubok': lambda x: x.get('bubok'),
        }
    },
    'Kik': {
        'url_hints': ('kik.me', 'kik.com'),
        'flags': ['{"firstName":"'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://kik.me/(?P<username>[^/]+).*',
                'to': 'https://ws2.kik.com/user/{username}',
            }
        ],
        'fields': {
            'fullname': lambda x: x.get('firstName') + ' ' + x.get('lastName'),
            'image': lambda x: x.get('displayPic'),
            'update_pic_at': lambda x: parse_datetime(x.get('displayPicLastModified')),
        }
    },
    'Docker Hub API': {
        'url_hints': ('hub.docker.com',),
        'flags': ['{"id":"', '"type":"User"}'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://hub.docker.com/u/(?P<username>[^/]+).*',
                'to': 'https://hub.docker.com/v2/users/{username}/',
            }
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'full_name': lambda x: x.get('full_name'),
            'location': lambda x: x.get('location'),
            'company': lambda x: x.get('company'),
            'created_at': lambda x: x.get('data_joined'),
            'type': lambda x: x.get('type'),
            'image': lambda x: x.get('gravatar_url'),
        }
    },
    'Mixcloud API': {
        'url_hints': ('mixcloud.com', 'api.mixcloud.com'),
        'flags': ['"key": "'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(www.)?mixcloud.com/(?P<username>[^/]+).*',
                'to': 'https://api.mixcloud.com/{username}/',
            }
        ],
        'fields': {
            'fullname': lambda x: x.get('fullname'),
            'username': lambda x: x.get('username'),
            'country': lambda x: x.get('country'),
            'city': lambda x: x.get('city'),
            'created_at': lambda x: x.get('created_time'),
            'updated_at': lambda x: x.get('updated_time'),
            'description': lambda x: x.get('blog'),
            'image': lambda x: x['pictures'].get('640wx640h'),
            'follower_count': lambda x: x.get('follower_count'),
            'following_count': lambda x: x.get('following_count'),
            'cloudcast_count': lambda x: x.get('cloudcast_count'),
            'favorite_count': lambda x: x.get('favorite_count'),
            'listen_count': lambda x: x.get('listen_count'),
            'is_pro': lambda x: x.get('is_pro'),
            'is_premium': lambda x: x.get('is_premium'),
        }
    },
    'binarysearch API': {
        'url_hints': ('binarysearch.com',),
        'flags': [',"preferredSubmissionPrivacy":'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://binarysearch.com/@/(?P<username>[^/]+).*',
                'to': 'https://binarysearch.com/api/users/{username}/profile',
            }
        ],
        'fields': {
            'uid': lambda x: x['user'].get('id'),
            'username': lambda x: x['user'].get('username'),
            'image': lambda x: x['user'].get('profilePic'),
            'location': lambda x: x['user'].get('location'),
            'created_at': lambda x: parse_datetime(x['user'].get('createTime')),
            'updated_at': lambda x: parse_datetime(x['user'].get('updateTime')),
            'bio': lambda x: x['user'].get('bio'),
            'work': lambda x: x['user'].get('work'),
            'college': lambda x: x['user'].get('college'),
            'Role': lambda x: x['user'].get('preferredRole'),
            'github_url': lambda x: x['user'].get('githubHandle'),
            'twitter_url': lambda x: x['user'].get('twitterHandle'),
            'linkedin_url': lambda x: x['user'].get('linkedinHandle'),
            'links': lambda x: x['user'].get('personalWebsite'),
            'is_admin': lambda x: x['user'].get('isAdmin'),
            'is_verified': lambda x: x['user'].get('isVerified'),
            'HistoryPublic': lambda x: x['user'].get('preferredHistoryPublic'),
            'RoomPublic': lambda x: x['user'].get('preferredRoomPublic'),
            'InviteOnly': lambda x: x['user'].get('preferredInviteOnly'),
        }
    },
    'pr0gramm API': {
        'url_hints': ('pr0gramm.com',),
        'flags': [',"likesArePublic":'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://pr0gramm.com/user/(?P<username>[^/]+).*',
                'to': 'https://pr0gramm.com/api/profile/info?name={username}',
            }
        ],
        'fields': {
            'uid': lambda x: x['user'].get('id'),
            'username': lambda x: x['user'].get('name'),
            'created_at': lambda x: parse_datetime(x['user'].get('registered')),
            'uploadCount': lambda x: x.get('uploadCount'),
            'commentCount': lambda x: x.get('commentCount'),
            'tagCount': lambda x: x.get('tagCount'),
            'likesArePublic': lambda x: x.get('likesArePublic'),
        }
    },
    'Aparat API': {
        'url_hints': ('aparat.com',),
        'flags': ['ProfileMore', 'aparat.com'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(www.)?aparat.com/(?P<username>[^/]+)$',
                'to': 'https://www.aparat.com/api/fa/v1/user/user/information/username/{username}',
            }
        ],
        'fields': {
            'uid': lambda x: x['data']['id'],
            'hashed_user_id': lambda x: x['data']['attributes']['hash_user_id'],
            'username': lambda x: x['data']['attributes']['username'],
            'fullname': lambda x: x['data']['attributes']['name'],
            'image': lambda x: x['data']['attributes']['pic_b'],
            'image_bg': lambda x: x['data']['attributes']['cover_src'],
            'follower_count': lambda x: x['data']['attributes']['follower_cnt'],  # not really a number
            'following_count': lambda x: x['data']['attributes']['follow_cnt'],  # not really a number
            'is_official': lambda x: x['data']['attributes']['official'],
            'is_banned': lambda x: x['data']['attributes']['banned'] != "no",
            'links': lambda x: [x['data']['attributes']['url']] + [i['link'] for i in
                                                                   x['included'][0]['attributes']['social']],
            'video_count': lambda x: x['data']['attributes']['video_cnt'],
            'bio': lambda x: x['data']['attributes']['description'],
            'created_at': lambda x: parse_datetime(x['data']['attributes']['start_date']),
        }
    },
    'UnstoppableDomains': {
        'url_hints': ('unstoppabledomains.com',),
        'flags': ['reservedForUserId', 'DomainProduct'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x['searchQuery'],
            'registered_domains': lambda x: [i["productCode"] for i in x["exact"] if i["status"] == "registered"],
            'protected_domains': lambda x: [i["productCode"] for i in x["exact"] if i["status"] == "protected"],
        }
    },
    'memory.lol': {
        'url_hints': ('memory.lol',),
        'flags': ['{"accounts":[{'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'fields': {
            'id': lambda x: x['accounts'][0]['id'],
            'known_usernames': lambda x: [i for i in x['accounts'][0]['screen_names']],
        }
    },
    'Duolingo API': {
        'url_hints': ('duolingo.com',),
        'flags': ['"users":[{', 'learningLanguage', 'duolingo.com'],
        'regex': r'^({[\S\s]+?})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'(?i)https?://(?:www\.)?duolingo\.com/profile/(?P<username>[^/?#]+)',
                'to': 'https://www.duolingo.com/2017-06-30/users?username={username}',
            }
        ],
        'fields': {
            'uid': lambda x: x['users'][0]['id'],
            'username': lambda x: x['users'][0]['username'],
            'fullname': lambda x: x['users'][0]['name'],
            'image': lambda x: enrich_link(x['users'][0].get('picture')) if x['users'][0].get('picture') else None,
            'created_at': lambda x: parse_datetime(x['users'][0].get('creationDate')),
            'url': lambda x: f"https://www.duolingo.com/profile/{x['users'][0]['username']}",
            'location': lambda x: x['users'][0].get('profileCountry'),
            'streak': lambda x: x['users'][0].get('streak'),
            'totalXp': lambda x: x['users'][0].get('totalXp'),
            'learningLanguage': lambda x: x['users'][0].get('learningLanguage'),
            'fromLanguage': lambda x: x['users'][0].get('fromLanguage')
        }
    },
    'TwitchTracker': {
        'url_hints': ('twitchtracker.com',),
        'flags': ['window.channel', 'og:site_name" content="TwitchTracker"'],
        # Inline script assigns a JS object literal (not JSON); capture fields by regex.
        'regex': (
            r'window\.channel\s*=\s*\{[\s\S]*?id:\s*(?P<twitch_channel_id>\d+)[\s\S]*?'
            r"name:\s*'(?P<twitch_username>[^']+)'[\s\S]*?"
            r"created_at:\s*'(?P<created_at>[^']+)'"
        ),
    },
    'Chess.com API': {
        'url_hints': ('chess.com', 'api.chess.com'),
        # Cloudflare challenges a browser User-Agent sent by a non-browser client
        'request_hosts': ('api.chess.com',),
        'request_headers': {'User-Agent': BOT_USER_AGENT},
        'flags': ['"player_id"', '"username"', '"status"'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(www\.)?chess\.com/member/(?P<username>[^/]+)/?.*',
                'to': 'https://api.chess.com/pub/player/{username}',
                'headers': {'User-Agent': BOT_USER_AGENT},
            },
        ],
        'fields': {
            'chess_user_id': lambda x: x.get('player_id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name'),
            'title': lambda x: x.get('title'),
            'image': lambda x: x.get('avatar'),
            'country_code': lambda x: (x.get('country') or '').rsplit('/', 1)[-1] if x.get('country') else '',
            'location': lambda x: x.get('location'),
            'follower_count': lambda x: x.get('followers'),
            'status': lambda x: x.get('status'),
            'is_streamer': lambda x: x.get('is_streamer'),
            'is_verified': lambda x: x.get('verified'),
            'twitch_url': lambda x: x.get('twitch_url'),
            'created_at': lambda x: parse_datetime(x.get('joined')) if x.get('joined') else '',
            'latest_activity_at': lambda x: parse_datetime(x.get('last_online')) if x.get('last_online') else '',
        },
    },
    'Roblox user API': {
        'url_hints': ('roblox.com', 'users.roblox.com'),
        'flags': ['"externalAppDisplayName"', '"hasVerifiedBadge"', '"isBanned"'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(www\.)?roblox\.com/users/(?P<id>\d+)/profile/?.*',
                'to': 'https://users.roblox.com/v1/users/{id}',
            },
        ],
        'fields': {
            'roblox_user_id': lambda x: x.get('id'),
            'username': lambda x: x.get('name'),
            'fullname': lambda x: x.get('displayName'),
            'created_at': lambda x: x.get('created'),
            'is_banned': lambda x: x.get('isBanned'),
            'is_verified': lambda x: x.get('hasVerifiedBadge'),
            'bio': lambda x: x.get('description'),
        },
    },
    'Roblox username lookup API': {
        'url_hints': ('roblox.com', 'users.roblox.com'),
        'flags': ['"requestedUsername"', '"hasVerifiedBadge"', '"data":[{'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: (x.get('data') or [{}])[0],
            json.dumps,
        ],
        'fields': {
            'roblox_user_id': lambda x: x.get('id'),
            'username': lambda x: x.get('name'),
            'fullname': lambda x: x.get('displayName'),
            'is_verified': lambda x: x.get('hasVerifiedBadge'),
        },
    },
    'MyAnimeList profile': {
        'url_hints': ('myanimelist.net',),
        'flags': ['myanimelist.net/profile', 'class="user-profile"', 'data-ga-click-param="uid:'],
        'regex': (
            r'property="og:url" content="https://myanimelist\.net/profile/(?P<mal_username>[^"]+)"[\s\S]*?'
            r'data-ga-click-param="uid:(?P<mal_uid>\d+)"'
        ),
    },
    'XVideos profile': {
        'url_hints': ('xvideos.com',),
        'flags': ['xvideos.com/profiles', 'id_user', 'xv-responsive'],
        'regex': r'"id_user":(?P<uid>\d+),"username":"(?P<username>[^"]+)","display":"(?P<fullname>[^"]*)"[\s\S]*?"sex":"(?P<gender>[^"]*)"[\s\S]*?'
                 r'Country:</strong>\s*<span>(?P<country>[^<]*)</span>[\s\S]*?'
                 r'Profile hits:</strong>\s*<span>(?P<profile_hits>[^<]*)</span>[\s\S]*?'
                 r'Subscribers:</strong>\s*<span>(?P<follower_count>[^<]*)</span>[\s\S]*?'
                 r'Signed up:</strong>\s*<span>(?P<created_at>[^(<]*)',
    },
    'lnk.bio': {
        'url_hints': ('lnk.bio',),
        'flags': ['__NEXT_DATA__', 'lnk.bio'],
        'regex': r'<script id="__NEXT_DATA__" type="application/json">([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lnk_bio_next_props,
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username') or x.get('slug'),
            'fullname': lambda x: x.get('displayName') or x.get('name') or x.get('title'),
            'bio': lambda x: x.get('bio') or x.get('description'),
            'image': lambda x: x.get('avatar') or x.get('image') or x.get('profileImage'),
            'links': lambda x: x.get('links') or x.get('socialLinks'),
        },
    },
    # Every MediaWiki wiki answers the same users query, so this is not just
    # Wikipedia. What differs between them is where api.php sits, and it is not
    # where the user page sits: on 105 of 157 wikis measured the two paths
    # disagree, /wiki for the page and /w for the API being the classic pair.
    # So candidates are built from the host and not from the page's own path —
    # that alone is the difference between 55% and 97% of them resolving. The
    # page announces its path in <link rel="EditURI">, but a url_mutation
    # rewrites the URL without ever seeing the page. Each miss costs a request,
    # since callers fetch every candidate.
    # The pipe in usprop stays unencoded: %7C is refused outright by some wikis.
    'MediaWiki API': {
        'url_hints': ('wikipedia.org', '/wiki/user:', '/user:'),
        'flags': ['"batchcomplete"', '"editcount"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [
            {
                # 60.5% of the wikis maigret knows keep api.php at the root
                'from': r'https?://(?P<host>[^/?#]+)[^?#]*?/(?:wiki/)?User:(?P<username>[^/?#]+)',
                'to': 'https://{host}/api.php?action=query&list=users&ususers={username}&usprop=editcount|registration|groups|gender&format=json',
                'headers': {'User-Agent': BOT_USER_AGENT},
            },
            {
                # another 31% under /w
                'from': r'https?://(?P<host>[^/?#]+)[^?#]*?/(?:wiki/)?User:(?P<username>[^/?#]+)',
                'to': 'https://{host}/w/api.php?action=query&list=users&ususers={username}&usprop=editcount|registration|groups|gender&format=json',
                'headers': {'User-Agent': BOT_USER_AGENT},
            },
            {
                # then /mediawiki
                'from': r'https?://(?P<host>[^/?#]+)[^?#]*?/(?:wiki/)?User:(?P<username>[^/?#]+)',
                'to': 'https://{host}/mediawiki/api.php?action=query&list=users&ususers={username}&usprop=editcount|registration|groups|gender&format=json',
                'headers': {'User-Agent': BOT_USER_AGENT},
            },
            {
                # and /wiki — the four together cover 97.6% of them
                'from': r'https?://(?P<host>[^/?#]+)[^?#]*?/(?:wiki/)?User:(?P<username>[^/?#]+)',
                'to': 'https://{host}/wiki/api.php?action=query&list=users&ususers={username}&usprop=editcount|registration|groups|gender&format=json',
                'headers': {'User-Agent': BOT_USER_AGENT},
            },
        ],
        'fields': {
            'uid': lambda x: x.get('query', {}).get('users', [{}])[0].get('userid'),
            'username': lambda x: x.get('query', {}).get('users', [{}])[0].get('name'),
            'edit_count': lambda x: x.get('query', {}).get('users', [{}])[0].get('editcount'),
            # empty on accounts older than the field itself — that is not a
            # failure to extract, the id is still there
            'created_at': lambda x: x.get('query', {}).get('users', [{}])[0].get('registration') or None,
            'gender': lambda x: x.get('query', {}).get('users', [{}])[0].get('gender') if x.get('query', {}).get('users', [{}])[0].get('gender') != 'unknown' else None,
            'groups': lambda x: ', '.join(g for g in x.get('query', {}).get('users', [{}])[0].get('groups', []) if g != '*') or None,
        },
    },
    # The user page itself carries no numeric id — MediaWiki keeps that behind
    # api.php, which only the mutation above reaches. What the page does carry is
    # wgRelevantUserName, and only when the account exists: on 14 wikis checked,
    # every one omitted it for a name nobody had registered. So this is the whole
    # of what maigret can read without spending a second request.
    'MediaWiki user page': {
        'url_hints': ('/wiki/user:', '/user:'),
        'flags': ['"wgRelevantUserName"', 'mw-body-content'],
        'regex': r'"wgRelevantUserName"\s*:\s*"(?P<username>[^"]+)"',
    },
    'Fandom MediaWiki API': {
        'url_hints': ('fandom.com',),
        'flags': ['"batchcomplete"', '"query"', '"users"'],
        'regex': r'^(\{[\s\S]*\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('query', {}).get('users', [{}])[0].get('userid'),
            'username': lambda x: x.get('query', {}).get('users', [{}])[0].get('name'),
        },
        'url_mutations': [{
            'from': r'https?://(?P<wiki>[^/]+)\.fandom\.com/wiki/User:(?P<username>[^/?#]+)',
            'to': 'https://{wiki}.fandom.com/api.php?action=query&list=users&ususers={username}&format=json',
        }],
    },
    'Substack public profile API': {
        'url_hints': ('substack.com',),
        'flags': ['"handle"', '"profile_set_up_at"'],
        'regex': r'^(\{[\s\S]*\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('handle'),
            'fullname': lambda x: x.get('name'),
            'bio': lambda x: x.get('bio'),
            'image': lambda x: x.get('photo_url'),
            'created_at': lambda x: x.get('profile_set_up_at') or None,
            'twitter_username': lambda x: (x.get('twitterAccount') or {}).get('screen_name') or None,
            'twitter_id': lambda x: (x.get('twitterAccount') or {}).get('twitter_id') or None,
            'publication_subdomain': lambda x: ((x.get('publicationUsers') or [{}])[0].get('publication') or {}).get('subdomain') or None,
            'publication_name': lambda x: ((x.get('publicationUsers') or [{}])[0].get('publication') or {}).get('name') or None,
            'publication_bio': lambda x: ((x.get('publicationUsers') or [{}])[0].get('publication') or {}).get('hero_text') or None,
            # Substack calls these subscribers, which is FIELDS.md's follower_count.
            # The number is rounded by Substack itself, not by us: a profile with
            # 1437 readers reports 1400, and one that hides the count reports 0
            'follower_count': lambda x: x.get('subscriberCountNumber') or None,
            # a bucket word -- Tens, Thousands, Hundreds of thousands -- which
            # arrives even on profiles that hide the number above. Prefixed because
            # an unprefixed follower_range would read as a standard counter field
            'substack_follower_range': lambda x: x.get('rough_num_free_subscribers') or None,
            # the paid-subscriber floor behind Substack's bestseller badge, 1000 or 10000
            'bestseller_tier': lambda x: x.get('bestseller_tier') or None,
            'image_cdn': lambda x: 'https://substackcdn.com/image/fetch/w_224,h_224,c_fill,f_webp,q_auto:good,fl_progressive:steep/' + __import__('urllib.parse', fromlist=['quote']).quote(x.get('photo_url', ''), safe='') if x.get('photo_url') else None,
        },
        'url_mutations': [{
            'from': r'https?://substack\.com/@(?P<username>[^/?#]+)',
            'to': 'https://substack.com/api/v1/user/{username}/public_profile',
        }],
    },
    'Lesswrong GraphQL API': {
        'url_hints': ('lesswrong.com',),
        'flags': ['"displayName"', '"slug"', '"karma"', '"createdAt"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('data', {}).get('user', {}).get('result', {}),
            json.dumps,
        ],
        'fields': {
            'fullname': lambda x: x.get('displayName'),
            'username': lambda x: x.get('slug'),
            'karma': lambda x: x.get('karma'),
            'bio': lambda x: x.get('bio') or None,
            'created_at': lambda x: x.get('createdAt'),
        },
    },
    'hashnode GraphQL API': {
        'url_hints': ('hashnode.com', 'gql.hashnode.com'),
        'flags': ['"dateJoined"', '"socialMediaLinks"'],
        'regex': r'^(\{[\s\S]*\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('data', {}).get('user', {}).get('username') if x.get('data', {}).get('user') else None,
            'fullname': lambda x: x.get('data', {}).get('user', {}).get('name') if x.get('data', {}).get('user') else None,
            'bio': lambda x: x.get('data', {}).get('user', {}).get('tagline') or None if x.get('data', {}).get('user') else None,
            'created_at': lambda x: x.get('data', {}).get('user', {}).get('dateJoined') if x.get('data', {}).get('user') else None,
            'twitter_username': lambda x: (x.get('data', {}).get('user', {}).get('socialMediaLinks', {}) or {}).get('twitter', '').rstrip('/').rsplit('/', 1)[-1] or None if x.get('data', {}).get('user') else None,
            'github_username': lambda x: (x.get('data', {}).get('user', {}).get('socialMediaLinks', {}) or {}).get('github', '').rstrip('/').rsplit('/', 1)[-1] or None if x.get('data', {}).get('user') else None,
            'website': lambda x: (x.get('data', {}).get('user', {}).get('socialMediaLinks', {}) or {}).get('website') or None if x.get('data', {}).get('user') else None,
        },
        'url_mutations': [{
            'from': r'https?://hashnode\.com/@(?P<username>[^/?#]+)',
            'to': 'https://gql.hashnode.com?query=%7Buser(username%3A%20%22{username}%22)%20%7B%20name%20username%20tagline%20dateJoined%20socialMediaLinks%20%7B%20twitter%20github%20linkedin%20website%20%7D%20%7D%7D',
        }],
    },
    'Rarible API': {
        'url_hints': ('rarible.com',),
        'flags': ['"createDate"', '"owner"', '"ref"'],
        'regex': r'^(\{[\s\S]*\})$',
        'extract_json': True,
        'fields': {
            'rarible_id': lambda x: x.get('id'),
            'rarible_owner': lambda x: x.get('owner'),
            'rarible_ref': lambda x: x.get('ref'),
            'rarible_type': lambda x: x.get('type'),
            'created_at': lambda x: x.get('createDate'),
        },
        'url_mutations': [{
            'from': r'https?://rarible\.com/(?P<username>[^/?#]+)$',
            'to': 'https://rarible.com/marketplace/api/v4/urls/{username}',
        }],
    },
    'CSSBattle': {
        'url_hints': ('cssbattle.dev',),
        'flags': ['__NEXT_DATA__', 'cssbattle.dev'],
        'regex': r'<script id="__NEXT_DATA__" type="application/json">([\s\S]+?)</script>',
        'extract_json': True,
        'fields': {
            'cssbattle_id': lambda x: x.get('props', {}).get('pageProps', {}).get('player', {}).get('id'),
            'cssbattle_username': lambda x: x.get('props', {}).get('pageProps', {}).get('player', {}).get('username'),
            'cssbattle_games_played': lambda x: x.get('props', {}).get('pageProps', {}).get('player', {}).get('gamesPlayed'),
            'cssbattle_score': lambda x: x.get('props', {}).get('pageProps', {}).get('player', {}).get('score'),
        },
    },
    'Max (max.ru) profile': {
        'url_hints': ('max.ru',),
        'flags': ['channel:{title:"'],
        'regex': r'channel:\{title:"(?P<max_title>[^"]*)",description:"(?P<max_description>[^"]*)",icon:"(?P<max_icon>[^"]*)",participantsCount:(?P<max_participants_count>\d+)\}',
    },
    'Bluesky API': {
        'url_hints': ('bsky.app', 'bsky.social', 'api.bsky.app'),
        'flags': ['"did":', '"handle":', '"followersCount"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [{
            'from': r'https?://bsky\.app/profile/(?P<handle>[^/?#]+)',
            'to': 'https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile?actor={handle}',
        }],
        'fields': {
            'uid': lambda x: x.get('did'),
            'username': lambda x: x.get('handle', '').removesuffix('.bsky.social') if x.get('handle') else None,
            'fullname': lambda x: x.get('displayName'),
            'bio': lambda x: x.get('description'),
            'image': lambda x: x.get('avatar'),
            'image_bg': lambda x: x.get('banner'),
            'created_at': lambda x: x.get('createdAt'),
            'follower_count': lambda x: x.get('followersCount'),
            'following_count': lambda x: x.get('followsCount'),
            'posts_count': lambda x: x.get('postsCount'),
        },
    },
    'Scratch API': {
        'url_hints': ('scratch.mit.edu',),
        'flags': ['"scratchteam"', '"history"', '"profile"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [{
            'from': r'https?://scratch\.mit\.edu/users/(?P<username>[^/?#]+)',
            'to': 'https://api.scratch.mit.edu/users/{username}',
        }],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'bio': lambda x: x.get('profile', {}).get('bio'),
            'status': lambda x: x.get('profile', {}).get('status'),
            'country': lambda x: x.get('profile', {}).get('country'),
            'image': lambda x: x.get('profile', {}).get('images', {}).get('90x90'),
            'created_at': lambda x: x.get('history', {}).get('joined'),
            'is_scratchteam': lambda x: x.get('scratchteam'),
        },
    },
    'DailyMotion API': {
        'url_hints': ('dailymotion.com',),
        'flags': ['"avatar_720_url"', '"followers_total"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [{
            'from': r'https?://(?:www\.)?dailymotion\.com/(?P<username>[^/?#]+)',
            'to': 'https://api.dailymotion.com/user/{username}?fields=id,username,screenname,description,avatar_720_url,cover_250_url,followers_total,following_total,videos_total,country,created_time,verified,url',
        }],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('screenname'),
            'bio': lambda x: x.get('description'),
            'image': lambda x: x.get('avatar_720_url'),
            'image_bg': lambda x: x.get('cover_250_url'),
            'follower_count': lambda x: x.get('followers_total'),
            'following_count': lambda x: x.get('following_total'),
            'videos_count': lambda x: x.get('videos_total'),
            'country': lambda x: x.get('country'),
            'created_at': lambda x: parse_datetime(x.get('created_time')),
            'is_verified': lambda x: x.get('verified'),
        },
    },
    'SlideShare': {
        'url_hints': ('slideshare.net',),
        'flags': ['slidesharecdn.com', '__NEXT_DATA__'],
        'regex': r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.+?)</script>',
        'extract_json': True,
        'transforms': [
            lambda x: next_data_page_props(json.loads(x), 'user'),
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'fullname': lambda x: x.get('name'),
            'username': lambda x: x.get('login'),
            'image': lambda x: x.get('photo'),
            'bio': lambda x: x.get('description'),
            'slideshow_count': lambda x: x.get('slideshowCount'),
            'follower_count': lambda x: x.get('followersCount'),
            'following_count': lambda x: x.get('followingCount'),
            'city': lambda x: x.get('city') or None,
            'country': lambda x: x.get('country') or None,
            'organization': lambda x: x.get('organization'),
            'occupation': lambda x: x.get('occupation'),
            'website': lambda x: x.get('url'),
            'is_suspended': lambda x: x.get('suspended'),
            'is_organization': lambda x: x.get('isOrganization'),
        },
    },
    'WordPress.org Profile': {
        'url_hints': ('profiles.wordpress.org',),
        'flags': ['profiles.wordpress.org', 'user-member-since'],
        'regex': r'<meta property="og:title" content="(?P<fullname>.+?) \(@(?P<username>[^)]+)\)[^"]*"[\s\S]*?<meta property="og:image" content="(?P<image>[^"]+)"',
    },
    'Weebly': {
        'url_hints': ('weebly.com',),
        'flags': ['cdn2.editmysite.com', 'com_currentSite', 'com_userID'],
        'regex': r'com_currentSite\s*=\s*"(?P<weebly_site_id>\d+)";\s*com_userID\s*=\s*"(?P<uid>\d+)"',
    },
    'Calendly': {
        'url_hints': ('calendly.com',),
        'flags': ['"unavailability_reason"', '"owning_user"', '"organization_uuid"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [{
            'from': r'https?://calendly\.com/(?P<username>[^/?#]+)(?:/.*)?',
            'to': 'https://calendly.com/api/booking/profiles/{username}',
        }],
        'fields': {
            'uid': lambda x: x.get('id'),
            'fullname': lambda x: x.get('name'),
            'username': lambda x: x.get('slug'),
            'bio': lambda x: x.get('description'),
            'image': lambda x: x.get('avatar_url') or x.get('logo_url'),
            'owner_uuid': lambda x: x.get('owning_user', {}).get('uuid'),
            'organization_uuid': lambda x: x.get('organization_uuid'),
            'timezone': lambda x: x.get('timezone'),
        },
    },
    'Google Play Developer': {
        'url_hints': ('play.google.com',),
        'flags': ['play.google.com/store', 'AF_initDataCallback'],
        'regex': r'<meta property="og:title" content="Android Apps by (?P<developer_name>.+?) on Google Play"',
    },
    'Amazon Author': {
        'url_hints': ('amazon.com', 'amazon.co.uk', 'amazon.de'),
        'flags': ['stores/author/', 'AuthorSubHeader'],
        'regex': r'"authorName":"(?P<author_name>[^"]+)"[\s\S]*?"authorId":"(?P<author_id>[^"]+)"[\s\S]*?"storeId":"(?P<store_id>[^"]+)"',
    },
    'Taplink': {
        'url_hints': ('taplink.cc',),
        'flags': ['og:site_name" content="Taplink"', 'at Taplink'],
        'regex': r'<meta property="og:image" content="(?P<image>[^"]+)"[\s\S]*?<meta property="og:title" content="(?P<fullname>.+?) at Taplink"[\s\S]*?<meta property="og:url" content="https://taplink\.cc/(?P<username>[^"]+)"',
    },
    'Product Hunt': {
        'url_hints': ('producthunt.com',),
        'flags': ['og:site_name" content="Product Hunt"', 'og:type" content="profile"'],
        'regex': r'<meta name="twitter:creator" content="@(?P<twitter_username>[^"]+)"[\s\S]*?<meta property="og:url" content="https://www\.producthunt\.com/@(?P<username>[^"]+)"',
    },
    'Chess.com HTML': {
        'url_hints': ('chess.com',),
        'flags': ['og:site_name" content="Chess.com"', 'Chess Profile'],
        'regex': r'<meta property="og:title" content="(?P<fullname>[^"]+?) \((?P<username>[^)]+)\) - Chess Profile"[\s\S]*?<meta property="og:image" content="(?P<image>[^"]+)"',
        'url_mutations': [{
            'from': r'https?://(?:www\.)?chess\.com/member/(?P<username>[^/?#]+)',
            'to': 'https://api.chess.com/pub/player/{username}',
            'headers': {'User-Agent': BOT_USER_AGENT},
        }],
    },
    'Roblox HTML': {
        'url_hints': ('roblox.com',),
        'flags': ['og:site_name" content="Roblox"', 'og:type" content="profile"'],
        'regex': r'<meta property="og:title" content="(?P<username>[^&\']+?)(?:&#x27;|\')?s Profile"[\s\S]*?<meta property="og:url" content="https://www\.roblox\.com/users/(?P<uid>\d+)/profile"[\s\S]*?<meta property="og:image" content="(?P<image>[^"]+)"',
        'url_mutations': [{
            'from': r'https?://(?:www\.)?roblox\.com/users/(?P<id>\d+)/profile',
            'to': 'https://users.roblox.com/v1/users/{id}',
        }],
    },
    'LeetCode GraphQL': {
        'url_hints': ('leetcode.com',),
        'url_mutations': [
            {
                'from': r'https?://leetcode\.com/(?:u/)?(?P<username>[^/]+)/?$',
                'to': 'https://leetcode.com/graphql?query=query%20userPublicProfile%28%24username%3A%20String%21%29%20%7B%20matchedUser%28username%3A%20%24username%29%20%7B%20username%20profile%20%7B%20realName%20aboutMe%20userAvatar%20countryName%20company%20school%20ranking%20%7D%20%7D%20%7D&variables=%7B%22username%22%3A%20%22{username}%22%7D',
            }
        ],
        'flags': ['"data":', '"matchedUser":', '"profile":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('data', {}).get('matchedUser', {}),
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('profile', {}).get('realName') or None,
            'bio': lambda x: x.get('profile', {}).get('aboutMe') or None,
            'image': lambda x: x.get('profile', {}).get('userAvatar'),
            'country': lambda x: x.get('profile', {}).get('countryName') or None,
            'company': lambda x: x.get('profile', {}).get('company') or None,
            'school': lambda x: x.get('profile', {}).get('school') or None,
            'ranking': lambda x: x.get('profile', {}).get('ranking'),
        },
    },
    'Boosty API': {
        'url_hints': ('boosty.to',),
        'flags': ['"owner":', '"avatarUrl":', '"signedQuery":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('owner', {}).get('id'),
            'fullname': lambda x: x.get('owner', {}).get('name'),
            'image': lambda x: x.get('owner', {}).get('avatarUrl'),
            'blog_title': lambda x: x.get('title'),
            'blog_description': lambda x: ' '.join(
                json.loads(b['content'])[0]
                for b in (x.get('description') or [])
                if b.get('type') in ('text', 'link') and b.get('content')
                and isinstance(json.loads(b['content']), list)
                and json.loads(b['content'])[0]
            ).strip() or None,
            'telegram_username': lambda x: (x.get('owner', {}).get('externalApps', {}).get('telegram', {}).get('username') or None),
        },
    },
    'Threads': {
        'url_hints': ('threads.net', 'threads.com'),
        'flags': ['Threads, Say more', 'barcelona'],
        'regex': r'(?:"data":{"user":)(.*)(?:},"extensions)',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('full_name'),
            'bio': lambda x: x.get('biography'),
            'image': lambda x: x.get('hd_profile_pic_versions', [{}])[-1].get('url'),
            'follower_count': lambda x: x.get('follower_count'),
            'is_verified': lambda x: x.get('is_verified'),
            'links': lambda x: [entry.get('url') for entry in x.get('bio_links')],
        }
    },
    'Smule': {
        'url_hints': ('smule.com',),
        'flags': ['smule.com', 'Profile: {"user"'],
        'regex': r'Profile:\s*(\{[^\n]+\})',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('user', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('account_id'),
            'username': lambda x: x.get('handle'),
            'image': lambda x: x.get('pic_url'),
            'follower_count': lambda x: x.get('followers'),
            'following_count': lambda x: x.get('followees'),
        },
    },
    'Warpcast API': {
        'url_hints': ('warpcast.com',),
        'flags': ['"result":', '"fid":', '"connectedAccounts":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['result']['user'],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('fid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName'),
            'bio': lambda x: x.get('profile', {}).get('bio', {}).get('text') or None,
            'image': lambda x: x.get('pfp', {}).get('url'),
            'url': lambda x: x.get('profile', {}).get('url') or None,
            'follower_count': lambda x: x.get('followerCount'),
            'following_count': lambda x: x.get('followingCount'),
            'twitter_username': lambda x: next(
                (a['username'] for a in x.get('connectedAccounts', [])
                 if a.get('platform') == 'x' and a.get('username')),
                None,
            ),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?warpcast\.com/(?P<username>[^/?#]+)',
            'to': 'https://client.warpcast.com/v2/user-by-username?username={username}',
        }],
    },
    'Paragraph API': {
        'url_hints': ('paragraph.com', 'paragraph.xyz'),
        'flags': ['"userId":', '"lowercase_url":', '"displayName":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'paragraph_user_id': lambda x: x.get('userId'),
            'fullname': _paragraph_fullname,
            'username': lambda x: (x.get('lowercase_url') or '').lstrip('@') or None,
            'bio': lambda x: (x.get('user', {}).get('authorBio') or '').strip() or None,
            'image': lambda x: x.get('user', {}).get('avatar_url') or x.get('logo_url') or None,
            'updated_at': lambda x: parse_datetime(x.get('updatedAt')),
            'latest_activity_at': lambda x: parse_datetime(x.get('latestPostModifiedTs')),
            'twitter_username': lambda x: (x.get('user', {}).get('social', {}).get('twitter') or x.get('social', {}).get('twitter') or '').strip() or None,
            'github_username': lambda x: (x.get('user', {}).get('social', {}).get('github') or '').strip() or None,
            'facebook_username': lambda x: (x.get('user', {}).get('social', {}).get('facebook') or '').strip() or None,
            'instagram_username': lambda x: (x.get('user', {}).get('social', {}).get('instagram') or '').strip() or None,
            'wallet_address': lambda x: x.get('user', {}).get('wallet_address') or None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?paragraph\.(?:com|xyz)/@(?P<username>[^/?#]+)',
            'to': 'https://paragraph.com/api/blogs/@{username}',
        }],
    },
    'Fragment': {
        'url_hints': ('fragment.com',),
        'flags': ['Fragment Auctions', 'tm-wallet'],
        'regex': r'<title>(?P<telegram_username>[^<]+?)\s*.\s*Fragment</title>[\s\S]*?class="table-cell-value tm-value icon-before icon-ton">(?P<sale_price>[^<]+)</div>[\s\S]*?href="https://tonviewer\.com/(?P<ton_wallet>[^"]+)" class="tm-wallet"[\s\S]*?<time datetime="(?P<purchased_at>[^"]+)"',
    },
    'Tonometerbot': {
        'url_hints': ('tonometerbot.com',),
        'flags': ['og:site_name" content="TonometerBot"'],
        'regex': r'og:title" content="@(?P<username>[^"]+)"[\s\S]*?og:description"\s+content="@[^,]+, Subscribers: (?P<subscriber_count>\d+), NFT.s: (?P<nft_count>\d+)',
    },
    'Spatial': {
        'url_hints': ('spatial.io',),
        'flags': ['"dehydratedState":', '"userID":', '"avatarImageURL":'],
        'regex': r'__NEXT_DATA__[^>]*>(\{[\s\S]+?\})\s*</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['props']['pageProps']['dehydratedState']['queries'][0]['state']['data'],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('userID'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName'),
            'bio': lambda x: x.get('about') or None,
            'image': lambda x: x.get('avatarImageURL') or None,
            'follower_count': lambda x: x.get('numFollowers'),
            'following_count': lambda x: x.get('numFollowing'),
            'discord_username': lambda x: x.get('socialLinks', {}).get('usernameDiscord') or None,
            'twitter_username': lambda x: x.get('socialLinks', {}).get('usernameTwitter') or None,
            'instagram_username': lambda x: x.get('socialLinks', {}).get('usernameInstagram') or None,
            'linkedin_username': lambda x: x.get('socialLinks', {}).get('usernameLinkedin') or None,
            'tiktok_username': lambda x: x.get('socialLinks', {}).get('usernameTiktok') or None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?spatial\.io/@(?P<username>[^/?#]+)',
            'to': 'https://www.spatial.io/@{username}',
        }],
    },
    'OpenSea': {
        'url_hints': ('opensea.io',),
        'flags': ['Profile | OpenSea', '"ProfilePage"'],
        'regex': r'<script type="application/ld\+json">(\{[\s\S]*?\})\s*</script>',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('name'),
            'uid': lambda x: x.get('mainEntity', {}).get('url', '').split('/')[-1] or None,
            'image': lambda x: x.get('mainEntity', {}).get('image') or None,
            'bio': lambda x: x.get('mainEntity', {}).get('description') or None,
            'links': lambda x: ', '.join(x.get('mainEntity', {}).get('sameAs', [])) or None,
        },
    },
    'Hive Blog': {
        'url_hints': ('hive.blog',),
        'flags': ['"userProfiles":', '"metadata":', '"reputation":'],
        'regex': r'<script[^>]*>(\{"community":[\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: list(x.get('userProfiles', {}).get('profiles', {}).values())[0],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('name'),
            'fullname': lambda x: x.get('metadata', {}).get('profile', {}).get('name') or None,
            'bio': lambda x: x.get('metadata', {}).get('profile', {}).get('about') or None,
            'image': lambda x: x.get('metadata', {}).get('profile', {}).get('profile_image') or None,
            'image_bg': lambda x: x.get('metadata', {}).get('profile', {}).get('cover_image') or None,
            'website': lambda x: x.get('metadata', {}).get('profile', {}).get('website') or None,
            'location': lambda x: x.get('metadata', {}).get('profile', {}).get('location') or None,
            'reputation': lambda x: x.get('reputation'),
            'posts_count': lambda x: x.get('post_count'),
            'follower_count': lambda x: x.get('stats', {}).get('followers'),
            'following_count': lambda x: x.get('stats', {}).get('following'),
            'created_at': lambda x: x.get('created'),
            'latest_activity_at': lambda x: x.get('active'),
        },
    },
    # https://pub.orcid.org/v3.0/{orcid}/record
    # Returns JSON only when `Accept: application/json` is sent; default is XML.
    # The richest single endpoint in the academic-OSINT chain: surfaces homepage,
    # social URLs, current employer, PhD institution, Scopus/ResearcherID IDs, etc.
    'ORCID API': {
        'url_hints': ('pub.orcid.org', 'orcid.org'),
        'flags': ['"orcid-identifier":', '"activities-summary":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'^https?://(?:www\.)?orcid\.org/(?P<orcid>\d{4}-\d{4}-\d{4}-\d{3}[\dX])/?$',
                'to': 'https://pub.orcid.org/v3.0/{orcid}/record',
                'headers': {'Accept': 'application/json'},
            },
        ],
        'fields': {
            'orcid': lambda x: safe_deep_get(x, 'orcid-identifier', 'path'),
            'fullname': lambda x: (' '.join(filter(None, [
                safe_deep_get(x, 'person', 'name', 'given-names', 'value'),
                safe_deep_get(x, 'person', 'name', 'family-name', 'value'),
            ])).strip() or None),
            'credit_name': lambda x: safe_deep_get(x, 'person', 'name', 'credit-name', 'value'),
            'bio': lambda x: safe_deep_get(x, 'person', 'biography', 'content'),
            'links': lambda x: [u['url']['value']
                                for u in safe_deep_get(x, 'person', 'researcher-urls', 'researcher-url', default=[]) or []
                                if safe_deep_get(u, 'url', 'value')] or None,
            'interests': lambda x: (', '.join(k['content']
                                              for k in safe_deep_get(x, 'person', 'keywords', 'keyword', default=[]) or []
                                              if k.get('content')) or None),
            'country_code': lambda x: safe_deep_get(x, 'person', 'addresses', 'address', 0, 'country', 'value'),
            'email': lambda x: safe_deep_get(x, 'person', 'emails', 'email', 0, 'email'),
            'other_names': lambda x: [o['content']
                                      for o in safe_deep_get(x, 'person', 'other-names', 'other-name', default=[]) or []
                                      if o.get('content')] or None,
            'external_ids': lambda x: ({e['external-id-type']: e['external-id-value']
                                        for e in safe_deep_get(x, 'person', 'external-identifiers', 'external-identifier', default=[]) or []
                                        if e.get('external-id-type')} or None),
            'company': lambda x: safe_deep_get(
                x, 'activities-summary', 'employments', 'affiliation-group', 0,
                'summaries', 0, 'employment-summary', 'organization', 'name'),
            'occupation': lambda x: safe_deep_get(
                x, 'activities-summary', 'employments', 'affiliation-group', 0,
                'summaries', 0, 'employment-summary', 'role-title'),
            'education_school': lambda x: safe_deep_get(
                x, 'activities-summary', 'educations', 'affiliation-group', 0,
                'summaries', 0, 'education-summary', 'organization', 'name'),
            'education_degree': lambda x: safe_deep_get(
                x, 'activities-summary', 'educations', 'affiliation-group', 0,
                'summaries', 0, 'education-summary', 'role-title'),
            'created_at': lambda x: safe_deep_get(x, 'history', 'submission-date', 'value'),
            'posts_count': lambda x: len(safe_deep_get(x, 'activities-summary', 'works', 'group', default=[]) or []) or None,
            'is_verified': lambda x: safe_deep_get(x, 'history', 'verified-primary-email'),
        },
    },
    # https://api.openalex.org/authors/orcid:{orcid}
    # Bibliometric stats + affiliations + research topics keyed off ORCID.
    'OpenAlex Authors API': {
        'url_hints': ('api.openalex.org', 'openalex.org'),
        'flags': ['"works_count":', '"cited_by_count":', '"summary_stats":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'^https?://(?:www\.)?orcid\.org/(?P<orcid>\d{4}-\d{4}-\d{4}-\d{3}[\dX])/?$',
                'to': 'https://api.openalex.org/authors/orcid:{orcid}',
            },
            {
                'from': r'^https?://openalex\.org/(?P<openalex_id>A\d+)/?$',
                'to': 'https://api.openalex.org/authors/{openalex_id}',
            },
        ],
        'fields': {
            'orcid': lambda x: (x.get('orcid') or '').replace('https://orcid.org/', '') or None,
            'openalex_id': lambda x: (x.get('id') or '').replace('https://openalex.org/', '') or None,
            'fullname': lambda x: x.get('display_name'),
            'name_alternatives': lambda x: x.get('display_name_alternatives') or None,
            'posts_count': lambda x: x.get('works_count'),
            'cited_by_count': lambda x: x.get('cited_by_count'),
            'h_index': lambda x: safe_deep_get(x, 'summary_stats', 'h_index'),
            'i10_index': lambda x: safe_deep_get(x, 'summary_stats', 'i10_index'),
            'company': lambda x: safe_deep_get(x, 'last_known_institutions', 0, 'display_name'),
            'country_code': lambda x: safe_deep_get(x, 'last_known_institutions', 0, 'country_code'),
            'institutions': lambda x: [i['display_name']
                                       for i in x.get('last_known_institutions') or []
                                       if i.get('display_name')] or None,
            'interests': lambda x: (', '.join(t['display_name']
                                              for t in (x.get('topics') or [])[:5]
                                              if t.get('display_name')) or None),
            'created_at': lambda x: x.get('created_date'),
            'updated_at': lambda x: x.get('updated_date'),
        },
    },
    # https://arxiv.org/a/{orcid}
    # NB: arXiv only links the page if the user explicitly connected ORCID
    # in arXiv's UI. A 404 (or empty list) does NOT prove "not on arXiv".
    'arXiv author page': {
        'url_hints': ('arxiv.org',),
        'flags': ["'s articles on arXiv"],
        'bs': True,
        'url_mutations': [
            {
                'from': r'^https?://(?:www\.)?orcid\.org/(?P<orcid>\d{4}-\d{4}-\d{4}-\d{3}[\dX])/?$',
                'to': 'https://arxiv.org/a/{orcid}',
            },
        ],
        'fields': {
            'fullname': lambda x: next(
                (h.get_text().split("'s articles on arXiv")[0].strip()
                 for h in x.find_all('h1')
                 if "'s articles on arXiv" in h.get_text()),
                None),
            'arxiv_ids': lambda x: list(dict.fromkeys(
                a['href'].split('/abs/', 1)[1].split('?')[0].rstrip('/')
                for a in x.find_all('a', href=True)
                if '/abs/' in a['href']
            )) or None,
            'posts_count': lambda x: len({
                a['href'].split('/abs/', 1)[1].split('?')[0].rstrip('/')
                for a in x.find_all('a', href=True)
                if '/abs/' in a['href']
            }) or None,
        },
    },
    # https://dblp.org/orcid/{orcid}.xml (and pid/XX/YY.xml)
    # XML person record; computer-science only. Affiliation, homepages,
    # cross-links to Scholar/ACM/Wikipedia/Wikidata/ISNI/ORCID all live here.
    # html.parser handles this fine (XMLParsedAsHTMLWarning is acceptable).
    'DBLP person record': {
        'url_hints': ('dblp.org',),
        'flags': ['<dblpperson ', '<author pid='],
        'bs': True,
        'url_mutations': [
            {
                'from': r'^https?://(?:www\.)?orcid\.org/(?P<orcid>\d{4}-\d{4}-\d{4}-\d{3}[\dX])/?$',
                'to': 'https://dblp.org/orcid/{orcid}.xml',
            },
            {
                'from': r'^https?://dblp\.org/pid/(?P<pid>[\w/]+)\.html$',
                'to': 'https://dblp.org/pid/{pid}.xml',
            },
        ],
        'fields': {
            'fullname': lambda x: x.find('dblpperson').get('name'),
            'dblp_pid': lambda x: x.find('dblpperson').get('pid'),
            'posts_count': lambda x: x.find('dblpperson').get('n'),
            'company': lambda x: (x.find('note', attrs={'type': 'affiliation'}).get_text()
                                  if x.find('note', attrs={'type': 'affiliation'}) else None),
            'awards': lambda x: [f"{n.get('label')}: {n.get_text()}"
                                 for n in x.find_all('note', attrs={'type': 'award'})] or None,
            # `<person>` wraps homepage+xref URLs; `<r>` blocks below it hold
            # per-publication URLs which would otherwise drown the signal.
            'links': lambda x: ([u.get_text() for u in x.find('person').find_all('url') if u.get_text()]
                                if x.find('person') else None) or None,
        },
    },
    # https://scholia.toolforge.org/orcid/{orcid} -> redirects to /author/{Q}
    # Page itself is JS-rendered (no name/works in HTML), but the canonical
    # link exposes the Wikidata QID — enough to pivot to Wikidata SPARQL.
    'Scholia author profile': {
        'url_hints': ('scholia.toolforge.org',),
        'flags': ['scholia.toolforge.org/author/Q', 'rel="canonical"'],
        'regex': r'<link rel="canonical" href="https?://scholia\.toolforge\.org/author/(?P<wikidata_qid>Q\d+)"',
        'url_mutations': [
            {
                'from': r'^https?://(?:www\.)?orcid\.org/(?P<orcid>\d{4}-\d{4}-\d{4}-\d{3}[\dX])/?$',
                'to': 'https://scholia.toolforge.org/orcid/{orcid}',
            },
        ],
    },
    'BuyMeACoffee': {
        'url_hints': ('buymeacoffee.com',),
        # Cloudflare challenges the profile page for non-browser clients; the
        # app's creator API, which the page itself loads, is not challenged
        'url_mutations': [{
            'from': r'https?://(?:www\.)?buymeacoffee\.com/(?P<username>[A-Za-z0-9_-]+)/?(?:[?#]|$)',
            'to': 'https://app.buymeacoffee.com/api/creators/slug/{username}',
        }],
        'flags': ['buymeacoffee.com', 'og:title'],
        'bs': True,
        'fields': {
            'fullname': lambda x: (
                (x.find('meta', property='og:title') and x.find('meta', property='og:title').get('content')) or
                (x.find('title') and x.find('title').text.replace(' - Buymeacoffee', '').strip())
            ),
            'bio': lambda x: (
                (x.find('meta', attrs={'name': 'description'}) and x.find('meta', attrs={'name': 'description'}).get('content')) or
                (x.find('meta', property='og:description') and x.find('meta', property='og:description').get('content'))
            ),
            'image': lambda x: (
                x.find('meta', property='og:image') and x.find('meta', property='og:image').get('content')
            ),
        }
    },
    'Snapchat': {
        'url_hints': ('snapchat.com',),
        # a browser User-Agent from a non-browser client gets a bare 403
        'request_hosts': ('snapchat.com',),
        'request_headers': {'User-Agent': BOT_USER_AGENT},
        # Not '@type":"ProfilePage' alone: schema.org is generic, the profile URL is
        # not. (The snapcode, the earlier second flag, is no longer on the page.)
        'flags': ['ProfilePage', 'www.snapchat.com/@'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_snapchat_profile],
        'fields': {
            'username': lambda x: x.get('username') or None,
            'fullname': lambda x: x.get('fullname') or None,
            'bio': lambda x: x.get('bio') or None,
            'url': lambda x: x.get('url') or None,
            'image': lambda x: x.get('image') or None,
            'snapcode_image': lambda x: x.get('snapcode_image') or None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?snapchat\.com/add/(?P<username>[^/?#]+)',
            'to': 'https://www.snapchat.com/@{username}',
            'headers': {'User-Agent': BOT_USER_AGENT},
        }],
    },
    'Discourse API': {
        'flags': ['"trust_level"', '"badge_count"', '"profile_view_count"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('user', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'title': lambda x: x.get('title') or None,
            'bio': lambda x: x.get('bio_raw') or None,
            'website': lambda x: x.get('website') or None,
            'location': lambda x: x.get('location') or None,
            'image': lambda x: x.get('avatar_template', '').replace('{size}', '240') or None,
            'trust_level': lambda x: x.get('trust_level'),
            'is_moderator': lambda x: x.get('moderator'),
            'is_admin': lambda x: x.get('admin'),
            'badge_count': lambda x: x.get('badge_count'),
            'views_count': lambda x: x.get('profile_view_count'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('last_seen_at'),
        },
        'url_mutations': [
            {
                # Matches /u/<name> and the sub-routes a profile link carries —
                # maigret stores Discourse accounts as /u/<name>/summary. The base
                # is captured rather than the host alone because plenty of forums
                # live under a path (freecodecamp.org/forum). Dots are allowed in
                # the name (a.shishkin is a real one); only a trailing .json is
                # refused, so an already mutated URL is left alone.
                'from': r'https?://(?P<base>[^?#]*?)/+u/(?P<username>[^/?#]+?)(?<!\.json)(?:/|$|[?#])',
                'to': 'https://{base}/u/{username}.json',
            },
        ],
    },
    'Flarum API': {
        'flags': ['"displayName"', '"joinTime"', '"username"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transform_needs_url': True,
        'transforms': [
            _flarum_user
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x['attributes'].get('username'),
            'fullname': lambda x: x['attributes'].get('displayName') or None,
            'image': lambda x: x['attributes'].get('avatarUrl') or None,
            'created_at': lambda x: x['attributes'].get('joinTime'),
        },
        'url_mutations': [
            {
                # Flarum profiles live at /u/<name>, the same route Discourse uses,
                # so both mutations are produced for such a link and only the one
                # whose answer matches the flags yields a result.
                # The base is captured for forums under a path;
                # a trailing .json is refused so a mutated Flarum URL is not mutated again.
                'from': r'https?://(?P<base>[^?#]*?)/+u/(?P<username>[^/?#]+?)(?<!\.json)(?:/|$|[?#])',
                'to': 'https://{base}/api/users?filter[q]={username}',
            },
        ],
    },
    'Bio Site': {
        'url_hints': ('bio.site',),
        'flags': ['window.initial_state=', 'media.bio.site', 'Bio Sites'],
        'regex': r'window\.initial_state=({[\s\S]+?});\s*window\.additionalRenderingContext=',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('metadata', {}).get('handle'),
            'fullname': lambda x: x.get('header', {}).get('name'),
            'bio': lambda x: x.get('header', {}).get('bio'),
            'image': lambda x: x.get('header', {}).get('profile_photo'),
            'image_bg': lambda x: x.get('header', {}).get('cover_photo'),
            'created_at': lambda x: parse_datetime(x.get('metadata', {}).get('created_at')),
            'updated_at': lambda x: parse_datetime(x.get('metadata', {}).get('last_updated_at')),
            'links': _bio_site_links,
            'instagram_username': lambda x: _bio_site_social_value(x, 'instagram'),
        },
    },
    'Faceit API': {
        'url_hints': ('faceit.com',),
        'flags': ['"payload"', '"skill_level_label"' ,'"registration_status_v2"'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('payload') or {},
            json.dumps,
        ],
        'url_mutations': [
            {
                'from': r'https?://(?:www\.)?faceit\.com/(?:[a-z]{2}/)?players/(?P<username>[^/?#]+).*',
                'to': 'https://www.faceit.com/api/users/v1/nicknames/{username}',
            },
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('nickname'),
            'image': lambda x: x.get('avatar'),
            'image_bg': lambda x: x.get('cover_image_url'),
            'country_code': lambda x: x.get('country', '').upper() if x.get('country') else None,
            'created_at': lambda x: parse_datetime_str(x.get('created_at')) if x.get('created_at') else None,
            'friends_count': lambda x: len(x.get('friends') or []),
            'faceit_game': lambda x: x.get('flag'),
            'faceit_elo': lambda x: _faceit_current_game(x).get('faceit_elo'),
            'faceit_skill_level': lambda x: _faceit_current_game(x).get('skill_level'),
            'faceit_region': lambda x: _faceit_current_game(x).get('region'),
            'steam_id': lambda x: x.get('platforms', {}).get('steam', {}).get('id64'),
            'steam_nickname': lambda x: x.get('platforms', {}).get('steam', {}).get('nickname'),
            'social_links': lambda x: _faceit_streaming_links(x),
        },
    },
    'Fansly API': {
        'url_hints': ('apiv2.fansly.com', 'fansly.com'),
        'flags': ['"subscriberCount"', '"timelineStats"', '"accountMediaLikes"'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: (x.get('response') or [{}])[0],
            json.dumps,
        ],
        'url_mutations': [
            {
                'from': r'https?://(?:www\.)?fansly\.com/(?P<username>[^/?#]+)',
                'to': 'https://apiv2.fansly.com/api/v1/account?usernames={username}',
            },
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName') or None,
            'follower_count': lambda x: x.get('followCount'),
            'subscriber_count': lambda x: x.get('subscriberCount'),
        },
    },
    # POST https://api.bunq.me/v1/bunqme-fundraiser-profile
    # body: {"pointer":{"type":"URL","value":"https://bunq.me/{username}"}}
    # header: X-Bunq-Client-Request-Id (any value). Returns 404 for unknown names.
    # The IBAN is the payee account bunq.me publishes for receiving payments.
    'bunq.me API': {
        'url_hints': ('api.bunq.me', 'bunq.me'),
        'flags': ['"BunqMeFundraiserProfile":', '"pointer":', '"alias":'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: safe_deep_get(x, 'Response', 0, 'BunqMeFundraiserProfile', 'uuid'),
            'username': lambda x: (safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'pointer', 'value', default=''
            ).rstrip('/').rsplit('/', 1)[-1] or None),
            'fullname': lambda x: safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'alias', 'display_name'
            ) or safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'alias', 'label_user', 'display_name'
            ),
            'image': lambda x: safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'alias', 'avatar', 'image', 0, 'urls', 0, 'url'
            ) or safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'alias', 'label_user', 'avatar',
                'image', 0, 'urls', 0, 'url'
            ),
            # bunq's alias.country, taken as-is. It is NOT derived from the IBAN and
            # may in theory differ from the IBAN's country (its first two letters).
            'country_code': lambda x: safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'alias', 'country'
            ) or None,
            'bio': lambda x: safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'description'
            ) or None,
            # Payee IBAN, verbatim. bunq currently issues IBANs in DE, FR, IE, ES, IT, NL.
            'iban': lambda x: safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'alias', 'iban'
            ) or None,
            # bunq invite/referral handle, kept verbatim. Either bunq-generated
            # (FirstnameColourAnimal[digits]) or initials + surname.
            'bunq_invite_username': lambda x: safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'invite_profile_name'
            ) or None,
            # PERSON or a business type, as returned by bunq
            'account_type': lambda x: safe_deep_get(
                x, 'Response', 0, 'BunqMeFundraiserProfile', 'alias', 'label_user', 'type'
            ) or None,
        },
    },
    'Codewars API': {
        'url_hints': ('codewars.com',),
        # ponytail: structural keys only — no user-dependent values (see FIELDS/flags rule)
        'flags': ['"honor":', '"leaderboardPosition":', '"codeChallenges":'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://(?:www\.)?codewars\.com/users/(?P<username>[^/?#]+).*',
                'to': 'https://www.codewars.com/api/v1/users/{username}',
            },
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'honor': lambda x: x.get('honor'),
            'clan': lambda x: x.get('clan') or None,
            'leaderboard_position': lambda x: x.get('leaderboardPosition'),
            'rank': lambda x: ((x.get('ranks') or {}).get('overall') or {}).get('name'),
            'rank_score': lambda x: ((x.get('ranks') or {}).get('overall') or {}).get('score'),
            'languages': lambda x: sorted((((x.get('ranks') or {}).get('languages')) or {}).keys()) or None,
            'challenges_completed': lambda x: (x.get('codeChallenges') or {}).get('totalCompleted'),
            'challenges_authored': lambda x: (x.get('codeChallenges') or {}).get('totalAuthored'),
        },
    },
    'Minds API': {
        'url_hints': ('minds.com',),
        # ponytail: structural keys only, present on any successful channel response
        'flags': ['"briefdescription":', '"icontime":', '"boostProPlus"'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('channel') or {},
            json.dumps,
        ],
        'url_mutations': [
            {
                'from': r'https?://(?:www\.)?minds\.com/(?P<username>[^/?#]+).*',
                'to': 'https://www.minds.com/api/v1/channel/{username}',
            },
        ],
        'fields': {
            'uid': lambda x: x.get('guid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('briefdescription') or None,
            'location': lambda x: x.get('city') or None,
            'gender': lambda x: x.get('gender') or None,
            'website': lambda x: x.get('website') or None,
            'is_verified': lambda x: x.get('verified'),
            'created_at': lambda x: parse_datetime(x['time_created']) if x.get('time_created') else None,
            'image': lambda x: 'https://www.minds.com/icon/{}/large/{}'.format(x['guid'], x.get('icontime')) if x.get('guid') else None,
            # social_profiles: [{key, value}] — scheme-less crosslink URLs (instagram/github/gitlab/...)
            'social_links': lambda x: [p.get('value') for p in (x.get('social_profiles') or []) if p.get('value')] or None,
        },
    },
    'HackerNoon API': {
        'url_hints': ('hackernoon.com', 'hackernoon-app.cloudfunctions.net'),
        # ponytail: all three present on any profile envelope, absent on the {"redirect":…}
        # case-mismatch response and the 404 {"ok":false} body — so neither is mis-parsed.
        'flags': ['"handle":', '"displayName":', '"socialMedia":'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('profile') or {},
            json.dumps,
        ],
        'url_mutations': [
            {
                'from': r'https?://(?:www\.)?hackernoon\.com/u/(?P<username>[^/?#]+).*',
                'to': 'https://us-central1-hackernoon-app.cloudfunctions.net/profilesApi/?handle={username}',
            },
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('handle'),
            'fullname': lambda x: x.get('displayName') or None,
            'bio': lambda x: x.get('bio') or None,
            'email': lambda x: x.get('email') or None,
            'image': lambda x: x.get('avatar'),
            # socialMedia values are mixed (bare handle vs full URL) — keep the platform label,
            # ponytail: per-platform username normalisation is a future enhancement.
            'social_accounts': lambda x: ['{}:{}'.format(k, v) for k, v in (x.get('socialMedia') or {}).items() if v] or None,
        },
    },
    'Polar API': {
        'url_hints': ('polar.sh', 'api.polar.sh'),
        'flags': ['"organization":{', '"slug":'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('organization') or {},
            json.dumps,
        ],
        'url_mutations': [
            {
                'from': r'https?://(?:www\.)?polar\.sh/(?P<username>[^/?#]+).*',
                'to': 'https://api.polar.sh/v1/customer-portal/organizations/{username}',
            },
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('slug'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('bio') or None,
            'company': lambda x: x.get('company') or None,
            'location': lambda x: x.get('location') or None,
            'blog': lambda x: x.get('blog') or None,
            'website': lambda x: x.get('website') or None,
            'email': lambda x: x.get('email') or None,
            'twitter_username': lambda x: x.get('twitter_username') or None,
            'image': lambda x: x.get('avatar_url'),
            # avatar is a GitHub CDN URL → the numeric u/{id} is the github_uid (same as GitHub API)
            'github_uid': lambda x: m.group(1) if (m := re.search(r'githubusercontent\.com/u/(\d+)', x.get('avatar_url') or '')) else None,
            'created_at': lambda x: x.get('created_at') or None,
        },
    },
    'thanks.dev API': {
        'url_hints': ('thanks.dev', 'api.thanks.dev'),
        'flags': ['"git":{', '"ghgl":'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'fields': {
            # shadow profiles (any GitHub user, not registered) set name to the literal `gh/{handle}`
            'fullname': lambda x: x.get('name') if x.get('name') and x.get('name') != 'gh/' + ((x.get('git') or {}).get('name') or '\0') else None,
            'bio': lambda x: x.get('bio') or None,
            'description': lambda x: x.get('resume') or None,
            'website': lambda x: x.get('url') or None,
            'linkedin_url': lambda x: x.get('li') or None,
            # `tw` is sometimes a bare handle, sometimes a full URL — normalise to the handle
            'twitter_username': lambda x: (x.get('tw') or '').rstrip('/').split('/')[-1] or None,
            'discord_invite': lambda x: x.get('dc') or None,
            'bluesky_handle': lambda x: x.get('bs') or None,
            'github_username': lambda x: (x.get('git') or {}).get('name'),
            'is_thanks_dev_user': lambda x: x.get('isTdUser'),
        },
    },
    'Matrix profile API': {
        # federated: works against any homeserver's /_matrix/client/v3/profile/@{user}:{hs} endpoint.
        # Body carries only display name + avatar; username/uid live in the request URL, not here.
        'url_hints': ('matrix.org', '_matrix/client'),
        'flags': ['"displayname":', '"avatar_url":'],
        'regex': r'^({[\S\s]+})$',
        'extract_json': True,
        'fields': {
            'fullname': lambda x: x.get('displayname') or None,
            # mxc://{server}/{id} → media thumbnail URL on matrix.org's media repo
            'image': lambda x: 'https://matrix-client.matrix.org/_matrix/client/v1/media/thumbnail/{}/{}?width=512&height=512&method=scale'.format(*x['avatar_url'][6:].split('/', 1)) if (x.get('avatar_url') or '').startswith('mxc://') and '/' in x['avatar_url'][6:] else None,
        },
    },
    "osu!": {
        "url_hints": ("osu.ppy.sh",),
        "flags": ["data-initial-data=", "osu-layout"],
        "regex": r'data-initial-data="([^"]*)"',
        "extract_json": True,
        "transforms": [
            lambda x: x.replace("&quot;", '"'),
            json.loads,
            lambda x: x.get("user"),
            json.dumps,
        ],
        "fields": {
            "uid": lambda x: x.get("id"),
            "username": lambda x: x.get("username"),
            "image": lambda x: x.get("avatar_url"),
            "image_bg": lambda x: x.get("cover_url"),
            "website": lambda x: x.get("website"),
            "occupation": lambda x: x.get("occupation"),
            "interests": lambda x: x.get("interests"),
            "country": lambda x: x.get("country").get("name"),
            "country_code": lambda x: x.get("country").get("code"),
            "location": lambda x: x.get("location"),
            "created_at": lambda x: x.get("join_date"),
            "latest_activity_at": lambda x: x.get("last_visit"),
            "follower_count": lambda x: x.get("follower_count"),
            "posts_count": lambda x: x.get("post_count"),
            "comments_count": lambda x: x.get("comments_count"),
            "is_deleted": lambda x: x.get("is_deleted"),
            "is_employee": lambda x: x.get("is_admin"),  # maybe not totally correct?
            "is_banned": lambda x: x.get(
                "is_restricted"
            ),  # maybe is_suspended instead of is_banned?
            "title": lambda x: x.get("title") or None,
            "is_bot": lambda x: x.get("is_bot"),
            "is_active": lambda x: x.get("is_active"),
            "is_supporter": lambda x: x.get("is_supporter"),
            "previous_usernames": lambda x: ', '.join(x.get("previous_usernames") or []) or None,
            "osu_pp": lambda x: (x.get("statistics") or {}).get("pp"),
            "osu_global_rank": lambda x: (x.get("statistics") or {}).get("global_rank"),
            "osu_country_rank": lambda x: (x.get("statistics") or {}).get("country_rank"),
            "osu_play_count": lambda x: (x.get("statistics") or {}).get("play_count"),
            "osu_hit_accuracy": lambda x: (x.get("statistics") or {}).get("hit_accuracy"),
            "social_links": lambda x: [
                {"discord": x.get("discord")},
                {"twitter/x": x.get("twitter")},
            ],
        },
    },
    # Lens Protocol account, shared by every Lens-built client (Hey, Orb,
    # Buttrfly, Tape, ...). The web clients are static SPAs; real data comes
    # from the Lens GraphQL API (POST https://api.lens.xyz/graphql). Maigret
    # does the POST itself and feeds the response body to extract(), so the
    # scheme matches by flags — no url_mutations (mutate_url can't POST).
    'Lens (Hey/Orb/Buttrfly) account': {
        'url_hints': ('api.lens.xyz', 'hey.xyz', 'orb.club', 'buttrfly.app'),
        'flags': ['"account":{', '"localName":', '"namespace":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: (x.get('data') or {}).get('account') or {},
            json.dumps,
        ],
        'fields': {
            'uid':              lambda x: x.get('address'),  # Ethereum wallet, reusable across Lens clients
            'username':         lambda x: (x.get('username') or {}).get('localName'),
            'lens_namespace':   lambda x: (x.get('username') or {}).get('namespace'),
            'fullname':         lambda x: (x.get('metadata') or {}).get('name'),
            'bio':              lambda x: (x.get('metadata') or {}).get('bio'),
            'image':            lambda x: (x.get('metadata') or {}).get('picture'),
            'image_bg':         lambda x: (x.get('metadata') or {}).get('coverPicture'),
            'location':         lambda x: _lens_attr((x.get('metadata') or {}).get('attributes'), 'location'),
            'website':          lambda x: _lens_attr((x.get('metadata') or {}).get('attributes'), 'website'),
            'twitter_username': lambda x: _lens_attr((x.get('metadata') or {}).get('attributes'), 'x', 'twitter'),
            'lens_score':       lambda x: x.get('score'),
            'created_at':       lambda x: parse_datetime_str(x['createdAt']) if x.get('createdAt') else None,
        },
    },
    'HuggingFace API': {
        'url_hints': ('huggingface.co',),
        'flags': ['"numModels":', '"numDatasets":', '"numSpaces":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'url_mutations': [
            {
                'from': r'https?://huggingface\.co/(?P<username>[^/?#]+)',
                'to': 'https://huggingface.co/api/users/{username}/overview',
            },
        ],
        'fields': {
            'uid': lambda x: x.get('_id'),
            'username': lambda x: x.get('user'),
            'fullname': lambda x: x.get('fullname') or None,
            'bio': lambda x: x.get('details') or None,
            'image': lambda x: x.get('avatarUrl') if x.get('avatarUrl') and x.get('avatarUrl').startswith('http') else ('https://huggingface.co' + x.get('avatarUrl') if x.get('avatarUrl') else None),
            'is_pro': lambda x: x.get('isPro'),
            'follower_count': lambda x: x.get('numFollowers'),
            'following_count': lambda x: x.get('numFollowing'),
            'likes_count': lambda x: x.get('numLikes'),
            'upvotes_count': lambda x: x.get('numUpvotes'),
            'created_at': lambda x: x.get('createdAt'),
            'huggingface_models': lambda x: x.get('numModels'),
            'huggingface_datasets': lambda x: x.get('numDatasets'),
            'huggingface_spaces': lambda x: x.get('numSpaces'),
            'huggingface_papers': lambda x: x.get('numPapers'),
        }
    },
    'HackerNews': {
        'url_hints': ('news.ycombinator.com',),
        'flags': ['>created:</td>', '>karma:</td>'],
        'regex': r'^([\s\S]+)$',
        'fields': {
            'username': lambda x: m.group(1) if (m := re.search(r'class="hnuser">([^<]+)</a>', x)) else None,
            'created_at': lambda x: m.group(1).strip() if (m := re.search(r'created:</td><td><span class="age"><a[^>]+>([^<]+)</a></span></td>', x)) else (m2.group(1).strip() if (m2 := re.search(r'created:</td><td>([^<]+)</td>', x)) else None),
            'karma': lambda x: int(re.sub(r'[^\d]', '', m.group(1))) if (m := re.search(r'karma:</td><td>([^<]+)</td>', x)) and re.sub(r'[^\d]', '', m.group(1)) else None,
            'bio': lambda x: re.sub(r'<[^>]+>', '', m.group(1)).strip() if (m := re.search(r'about:</td><td[^>]*>(.*?)</td>', x, re.DOTALL)) else None,
        }
    },
    'Teletype': {
        'url_hints': ('teletype.in',),
        'flags': [
            'window.__PUBLIC_PATH__=\'https://teletype.in/\'',
            'property="og:site_name" content="Teletype"',
            'teletype.in/rss/',
        ],
        'regex': r'window\.__INITIAL_STATE__=(\{[\s\S]+?\});window\.__PUBLIC_PATH__=',
        'extract_json': True,
        'transforms': [
            json.loads,
            _extract_teletype_blog,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('uri'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('userpic') or None,
            'is_verified': lambda x: x.get('verified'),
            'follower_count': lambda x: x.get('subscriptions'),
            'following_count': lambda x: x.get('subscribed'),
            'website': lambda x: x.get('domain') or None,
            'posts_count': lambda x: x.get('posts_count'),
            'topics': lambda x: x.get('topics') or None,
            'url': lambda x: (
                'https://teletype.in/@{}'.format(x['uri'])
                if x.get('uri') else None
            )
        },
    },
    'GDBrowser API': {
        'url_hints': ('gdbrowser.com',),
        'flags': ['"playerID":', '"accountID":', '"userCoins":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'uid': lambda x: x.get('playerID'),
            'gd_account_id': lambda x: x.get('accountID'),
            'youtube_username': lambda x: x.get('youtube') or None,
            'twitter_username': lambda x: x.get('twitter') or None,
            'twitch_username': lambda x: x.get('twitch') or None,
            'discord_username': lambda x: x.get('discord') or None,
            'instagram_username': lambda x: x.get('instagram') or None,
            'tiktok_username': lambda x: x.get('tiktok') or None,
            'website': lambda x: x.get('customLink') or None,
        },
        'url_mutations': [{
            'from': r'https?://gdbrowser\.com/u/(?P<username>[^/?#]+)',
            'to': 'https://gdbrowser.com/api/profile/{username}',
        }],
    },
    'StreamElements API': {
        'url_hints': ('streamelements.com',),
        'flags': ['"providerId":', '"broadcasterType":', '"isPartner":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('_id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName'),
            'image': lambda x: x.get('avatar') or None,
            'provider': lambda x: x.get('provider'),
            'provider_id': lambda x: x.get('providerId'),
            'is_partner': lambda x: x.get('isPartner'),
        },
        'url_mutations': [{
            'from': r'https?://streamelements\.com/(?P<username>[^/?#]+)',
            'to': 'https://api.streamelements.com/kappa/v2/channels/{username}',
        }],
    },
    'Streamlabs API': {
        'url_hints': ('streamlabs.com',),
        'flags': ['"primary_account":', '"ab_test_group":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'image': lambda x: x.get('logo') or None,
            'primary_account_type': lambda x: x.get('primary_account', {}).get('type'),
            'primary_account_id': lambda x: x.get('primary_account', {}).get('id'),
            'primary_account_username': lambda x: x.get('primary_account', {}).get('username'),
        },
        'url_mutations': [{
            'from': r'https?://streamlabs\.com/(?P<username>[^/?#]+)',
            'to': 'https://streamlabs.com/api/v6/user/{username}',
        }],
    },
    'Donatty API': {
        'url_hints': ('donatty.com',),
        'flags': ['"response":', '"registrationDate":', '"refId":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['response'],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('refId'),
            'username': lambda x: x.get('name'),
            'fullname': lambda x: x.get('displayName'),
            'image': lambda x: x.get('picture', {}).get('source') or None,
            'created_at': lambda x: x.get('registrationDate'),
            'twitch_url': lambda x: x.get('twitch', {}).get('url') or None,
            'twitch_username': lambda x: x.get('twitch', {}).get('url', '').rstrip('/').split('/')[-1] or None,
        },
        'url_mutations': [{
            'from': r'https?://donatty\.com/(?P<username>[^/?#]+)',
            'to': 'https://api.donatty.com/users/find/{username}',
        }],
    },
    'VisnessCard API': {
        'url_hints': ('visnesscard.com',),
        'flags': ['"card_id":', '"end_point":', '"business_title":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('card_id'),
            'username': lambda x: x.get('end_point'),
            'fullname': lambda x: ' '.join(filter(None, [x.get('first_name'), x.get('last_name')])) or None,
            'email': lambda x: x.get('email') or None,
            'company': lambda x: x.get('company_name') or None,
            'business_title': lambda x: x.get('business_title') or None,
            'location': lambda x: ', '.join(filter(None, [x.get('address'), x.get('suite'), x.get('city'), x.get('state'), x.get('zip')])) or None,
            'website': lambda x: x.get('company_website_1') or x.get('company_website_2') or None,
            'image': lambda x: (x.get('icons', [{}])[0].get('image_key') if x.get('icons') else None) or x.get('android_icon_key') or None,
            'views_count': lambda x: x.get('unique_views') or x.get('views'),
            'created_at': lambda x: x.get('date_created'),
        },
        'url_mutations': [{
            'from': r'https?://my\.visnesscard\.com/(?P<username>[^/?#]+)',
            'to': 'https://my.visnesscard.com/Home/GetCard/{username}',
        }],
    },
    'Codeforces API': {
        'url_hints': ('codeforces.com',),
        'flags': ['"status":"OK"', '"handle":', '"maxRating":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['result'][0],
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('handle'),
            'fullname': lambda x: ' '.join(filter(None, [x.get('firstName'), x.get('lastName')])) or None,
            'country': lambda x: x.get('country') or None,
            'city': lambda x: x.get('city') or None,
            'organization': lambda x: x.get('organization') or None,
            'image': lambda x: x.get('avatar'),
            'image_bg': lambda x: x.get('titlePhoto') or None,
            'rank': lambda x: x.get('rank'),
            'max_rank': lambda x: x.get('maxRank'),
            'rating': lambda x: x.get('rating'),
            'max_rating': lambda x: x.get('maxRating'),
            'contribution': lambda x: x.get('contribution'),
            'follower_count': lambda x: x.get('friendOfCount'),
            'created_at': lambda x: x.get('registrationTimeSeconds'),
        },
        'url_mutations': [{
            'from': r'https?://codeforces\.com/profile/(?P<username>[^/?#]+)',
            'to': 'https://codeforces.com/api/user.info?handles={username}',
        }],
    },
    'Discogs API': {
        'url_hints': ('discogs.com',),
        'flags': ['"wantlist_url":', '"releases_contributed":', '"inventory_url":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('profile') or None,
            'location': lambda x: x.get('location') or None,
            'website': lambda x: x.get('home_page') or None,
            'image': lambda x: x.get('avatar_url') or None,
            'image_bg': lambda x: x.get('banner_url') or None,
            'created_at': lambda x: x.get('registered'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?discogs\.com/user/(?P<username>[^/?#]+)',
            'to': 'https://api.discogs.com/users/{username}',
        }],
    },
    'iNaturalist API': {
        'url_hints': ('inaturalist.org',),
        'flags': ['"total_results":', '"observations_count":', '"identifications_count":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['results'][0],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('login'),
            'fullname': lambda x: x.get('name') or None,
            'image': lambda x: x.get('icon_url') or None,
            'orcid': lambda x: x.get('orcid') or None,
            'observations_count': lambda x: x.get('observations_count'),
            'species_count': lambda x: x.get('species_count'),
            'identifications_count': lambda x: x.get('identifications_count'),
            'created_at': lambda x: x.get('created_at'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?inaturalist\.org/people/(?P<username>[^/?#]+)',
            'to': 'https://api.inaturalist.org/v1/users/{username}',
        }],
    },
    'Pronouny API': {
        'url_hints': ('pronouny.xyz',),
        'flags': ['"pronouns":', '"nouns":', '"isPublic":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('_id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x['names'][0] if isinstance(x.get('names'), list) and x['names'] and isinstance(x['names'][0], str) else (x['names'][0].get('name') if isinstance(x.get('names'), list) and x['names'] and isinstance(x['names'][0], dict) else None),
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('profileImageURL') if x.get('profileImageURL', '').startswith('http') else None,
            'pronouns': lambda x: ', '.join(p.get('pattern', '').split('/')[0] + '/' + p.get('pattern', '').split('/')[1] if '/' in p.get('pattern', '') else p.get('pattern', '') for p in x.get('pronouns', []) if isinstance(p, dict)) or None,
            'created_at': lambda x: x.get('created'),
        },
        'url_mutations': [{
            'from': r'https?://pronouny\.xyz/u/(?P<username>[^/?#]+)',
            'to': 'https://pronouny.xyz/api/users/profile/username/{username}',
        }],
    },
    'Zepeto API': {
        'url_hints': ('zepeto.io', 'zepeto.me'),
        'flags': ['"zepetoId":', '"hashCode":', '"isCreator":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('zepetoId'),
            'fullname': lambda x: x.get('name') or None,
            'hash_code': lambda x: x.get('hashCode'),
            'image': lambda x: x.get('profilePic') or None,
            'bio': lambda x: x.get('statusMessage') or None,
            'country': lambda x: x.get('nationality') or None,
            'occupation': lambda x: x.get('job') or None,
            'is_creator': lambda x: x.get('isCreator'),
            'follower_count': lambda x: x.get('followerCount'),
            'following_count': lambda x: x.get('followingCount'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?zepeto\.me/profile/(?P<username>[^/?#]+)',
            'to': 'https://gw-napi.zepeto.io/profiles/{username}',
        }],
    },
    'OnlyFans API': {
        'url_hints': ('onlyfans.com',),
        'flags': ['"isPerformer":', '"subscribersCount":', '"joinDate":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name'),
            'bio': lambda x: x.get('about'),
            'website': lambda x: x.get('website') or None,
            'location': lambda x: x.get('location') or None,
            'image': lambda x: x.get('avatar'),
            'image_bg': lambda x: x.get('header') or None,
            'created_at': lambda x: x.get('joinDate'),
            'latest_activity_at': lambda x: x.get('lastSeen') or None,
            'is_verified': lambda x: x.get('isVerified'),
            'is_performer': lambda x: x.get('isPerformer'),
            'is_adult_content': lambda x: x.get('isAdultContent'),
            'posts_count': lambda x: x.get('postsCount'),
            'photos_count': lambda x: x.get('photosCount'),
            'videos_count': lambda x: x.get('videosCount'),
            'follower_count': lambda x: x.get('subscribersCount'),
            'favorites_count': lambda x: x.get('favoritedCount'),
            'subscribe_price': lambda x: x.get('subscribePrice'),
        },
    },
    'eToro API': {
        'url_hints': ('etoro.com',),
        'flags': ['"gcid":', '"realCID":', '"allowDisplayFullName":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('gcid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: ' '.join(filter(None, [x.get('firstName'), x.get('lastName')])) or None,
            'bio': lambda x: x.get('aboutMe') or None,
            'country': lambda x: x.get('country'),
            'language': lambda x: x.get('languageIsoCode'),
            'image': lambda x: next((a['url'] for a in x.get('avatars', []) if a.get('width') == 150), None),
            'is_verified': lambda x: x.get('isVerified'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?etoro\.com/people/(?P<username>[^/?#]+)',
            'to': 'https://www.etoro.com/api/logininfo/v1.1/users/{username}',
        }],
    },
    'Gettr API': {
        'url_hints': ('gettr.com',),
        'flags': ['"nickname":', '"flw":', '"dsc":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('result', {}).get('data', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('_id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('nickname') or None,
            'bio': lambda x: x.get('dsc') or None,
            'website': lambda x: x.get('website') or None,
            'location': lambda x: x.get('location') or None,
            'language': lambda x: x.get('lang') or None,
            'image': lambda x: x.get('ico') or None,
            'image_bg': lambda x: x.get('bgimg') or None,
            'is_verified': lambda x: x.get('vrf'),
            'follower_count': lambda x: x.get('flw'),
            'created_at': lambda x: x.get('cdate'),
        },
        'url_mutations': [{
            'from': r'https?://gettr\.com/user/(?P<username>[^/?#]+)',
            'to': 'https://gettr.com/api/s/uinf/{username}',
        }],
    },
    'Habbo API': {
        'url_hints': ('habbo.com', 'habbo.de', 'habbo.fr', 'habbo.es',
                      'habbo.it', 'habbo.nl', 'habbo.fi', 'habbo.com.br',
                      'habbo.com.tr'),
        'flags': ['"uniqueId":', '"figureString":', '"memberSince":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('uniqueId'),
            'username': lambda x: x.get('name'),
            'bio': lambda x: x.get('motto') or None,
            'is_online': lambda x: x.get('online'),
            'created_at': lambda x: x.get('memberSince'),
            'latest_activity_at': lambda x: x.get('lastAccessTime') or None,
            'level': lambda x: x.get('currentLevel'),
            'experience': lambda x: x.get('totalExperience'),
            'is_profile_visible': lambda x: x.get('profileVisible'),
        },
        'url_mutations': [
            {'from': r'https?://www\.habbo\.com/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.com/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.de/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.de/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.fr/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.fr/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.es/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.es/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.it/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.it/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.nl/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.nl/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.fi/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.fi/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.com\.br/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.com.br/api/public/users?name={username}'},
            {'from': r'https?://www\.habbo\.com\.tr/profile/(?P<username>[^/?#]+)',
             'to': 'https://www.habbo.com.tr/api/public/users?name={username}'},
        ],
    },
    'Hackadvisor API': {
        'url_hints': ('hackadvisor.io',),
        'flags': ['"crypto_wallet_address":', '"bb_platform":', '"accounts":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: ' '.join(filter(None, [x.get('first_name'), x.get('last_name')])) or None,
            'bio': lambda x: x.get('bio') or None,
            'crypto_wallet': lambda x: x.get('crypto_wallet_address') or None,
        },
        'url_mutations': [{
            'from': r'https?://hackadvisor\.io/hacker/(?P<username>[^/?#]+)',
            'to': 'https://hackadvisor.io/api/v2/profile/{username}/',
        }],
    },
    'Pillowfort JSON API': {
        'url_hints': ('pillowfort.social',),
        'flags': ['"posts":', '"rebloggable":', '"avatar_url":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('posts', [{}])[0] if isinstance(x.get('posts'), list) and x['posts'] else {},
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('user_id'),
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('avatar_url') or None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?pillowfort\.social/(?P<username>[^/?#]+)',
            'to': 'https://www.pillowfort.social/{username}/json/?p=1',
        }],
    },
    'Scored API': {
        'url_hints': ('scored.co',),
        'flags': ['"post_score":', '"comment_score":', '"moderates":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('users', [{}])[0] if isinstance(x.get('users'), list) and x['users'] else {},
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('profile_picture') or None,
            'is_admin': lambda x: x.get('is_admin'),
            'post_score': lambda x: x.get('post_score'),
            'comment_score': lambda x: x.get('comment_score'),
            'created_at': lambda x: x.get('created'),
        },
        'url_mutations': [{
            'from': r'https?://scored\.co/u/(?P<username>[^/?#]+)',
            'to': 'https://scored.co/api/v2/user/about.json?user={username}',
        }],
    },
    'YesWeHack API': {
        'url_hints': ('yeswehack.com',),
        'flags': ['"hunter_profile":', '"nb_reports":', '"kyc_status":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: ' '.join(filter(None, [x.get('public_firstname'), x.get('public_lastname')])) or None,
            'image': lambda x: x.get('avatar') or None,
            'country': lambda x: x.get('nationality') or None,
            'website': lambda x: (x.get('hunter_profile') or {}).get('website_url') or None,
            'github_username': lambda x: (x.get('hunter_profile') or {}).get('github') or None,
            'twitter_username': lambda x: (x.get('hunter_profile') or {}).get('twitter') or None,
            'rank': lambda x: x.get('rank'),
            'reports_count': lambda x: x.get('nb_reports'),
            'points': lambda x: x.get('points'),
            'impact': lambda x: x.get('impact'),
            'created_at': lambda x: x.get('joined_on'),
        },
        'url_mutations': [{
            'from': r'https?://yeswehack\.com/hunters/(?P<username>[^/?#]+)',
            'to': 'https://api.yeswehack.com/hunters/{username}',
        }],
    },
    'Destream API': {
        'url_hints': ('destream.net',),
        'flags': ['"userName":', '"logoImageUrl":', '"liveStream":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('userName'),
            'image': lambda x: x.get('logoImageUrl') or None,
        },
        'url_mutations': [{
            'from': r'https?://destream\.net/live/(?P<username>[^/?#]+)',
            'to': 'https://api.destream.net/siteapi/v2/live/details/{username}',
        }],
    },
    'Tipeeestream API': {
        'url_hints': ('tipeeestream.com',),
        'flags': ['"tipper_number":', '"paymentMeans":', '"aclPage":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: (x.get('user') or {}).get('id'),
            'username': lambda x: x.get('slug'),
            'fullname': lambda x: (x.get('user') or {}).get('pseudo') or None,
            'image': lambda x: x.get('avatar') or None,
            'image_bg': lambda x: x.get('cover') or None,
            'language': lambda x: (x.get('user') or {}).get('userLanguage') or None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?tipeeestream\.com/(?P<username>[^/?#]+)',
            'to': 'https://www.tipeeestream.com/v3.0/pages/{username}',
        }],
    },
    'Komi API': {
        'url_hints': ('komi.io',),
        'flags': ['"accountStatus":', '"talentProfile":', '"hasBooking":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: (x.get('talentProfile') or {}).get('displayName') or None,
            'bio': lambda x: (x.get('talentProfile') or {}).get('bio') or None,
            'image': lambda x: x.get('avatar') or (x.get('talentProfile') or {}).get('avatar') or None,
            'website': lambda x: (x.get('talentProfile') or {}).get('website') or None,
            'instagram_username': lambda x: (x.get('talentProfile') or {}).get('instagram') or None,
            'youtube_channel': lambda x: (x.get('talentProfile') or {}).get('youtube') or None,
        },
        'url_mutations': [{
            'from': r'https?://(?P<username>[^./?#]+)\.komi\.io',
            'to': 'https://api.komi.io/api/talent/usernames/{username}',
        }],
    },
    'Cropty API': {
        'url_hints': ('cropty.io',),
        'flags': ['"ref_code":', '"ref_link":', '"nickname":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('data', {}),
            json.dumps,
        ],
        'fields': {
            'fullname': lambda x: x.get('name') or None,
            'username': lambda x: x.get('nickname'),
            'image': lambda x: x.get('image') or None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?cropty\.io/@(?P<username>[^/?#]+)',
            'to': 'https://api.cropty.io/v1/auth/{username}',
        }],
    },
    'Redgifs API': {
        'url_hints': ('redgifs.com',),
        'flags': ['"profileImageUrl":', '"publishedGifs":', '"creationtime":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('description') or None,
            'image': lambda x: x.get('profileImageUrl') or None,
            'website': lambda x: x.get('profileUrl') or None,
            'is_verified': lambda x: x.get('verified'),
            'follower_count': lambda x: x.get('followers'),
            'following_count': lambda x: x.get('following'),
            'views_count': lambda x: x.get('views'),
            'likes_count': lambda x: x.get('likes'),
            'gifs_count': lambda x: x.get('gifs'),
            'created_at': lambda x: x.get('creationtime'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?redgifs\.com/users/(?P<username>[^/?#]+)',
            'to': 'https://api.redgifs.com/v1/users/{username}',
        }],
    },
    'Tappy API': {
        'url_hints': ('tappy.tech',),
        'flags': ['"header_logo":', '"social_order":', '"accent_color":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('user_id'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('photo') or None,
            'image_bg': lambda x: x.get('banner_image') or x.get('header_logo') or None,
            'created_at': lambda x: x.get('created_at'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?tappy\.tech/(?P<username>[^/?#]+)',
            'to': 'https://api.tappy.tech/api/profile/username/{username}',
        }],
    },
    'Komoot API': {
        'url_hints': ('komoot.com', 'komoot.de'),
        'flags': ['"display_name":', '"_links":', 'komoot'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('display_name') or None,
            'image': lambda x: (x.get('avatar') or {}).get('src') if isinstance(x.get('avatar'), dict) else None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?komoot\.com/user/(?P<username>[^/?#]+)',
            'to': 'https://api.komoot.de/v007/users/{username}/',
        }],
    },
    'Tapitag API': {
        'url_hints': ('tapitag.co',),
        'flags': ['"profileDetail":', '"rfnumber":', '"privacystatus":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: (x.get('data') or {}).get('profileDetail', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uuid') or x.get('id'),
            'username': lambda x: x.get('rfnumber'),
            'fullname': lambda x: ' '.join(filter(None, [x.get('first_name'), x.get('last_name')])) or None,
            'email': lambda x: x.get('email') or None,
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('image') or None,
            'image_bg': lambda x: x.get('bannerimage') or None,
        },
        'url_mutations': [{
            'from': r'https?://account\.tapitag\.co/(?P<username>[^/?#]+)',
            'to': 'https://account.tapitag.co/tapitag/api/v1/{username}',
        }],
    },
    'Vivino API': {
        'url_hints': ('vivino.com',),
        'flags': ['"seo_name":', '"is_featured":', '"statistics":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('seo_name'),
            'fullname': lambda x: x.get('alias') or None,
            'bio': lambda x: x.get('bio') or None,
            'website': lambda x: x.get('website') or None,
            'image': lambda x: x.get('image', {}).get('location') or None,
            'image_bg': lambda x: x.get('background_image', {}).get('location') or None,
            'language': lambda x: x.get('language') or None,
            'country': lambda x: (x.get('address') or {}).get('country') or None,
            'is_premium': lambda x: x.get('is_premium'),
            'follower_count': lambda x: (x.get('statistics') or {}).get('followers_count'),
            'following_count': lambda x: (x.get('statistics') or {}).get('followings_count'),
            'ratings_count': lambda x: (x.get('statistics') or {}).get('ratings_count'),
            'reviews_count': lambda x: (x.get('statistics') or {}).get('reviews_count'),
            'wishlist_count': lambda x: (x.get('statistics') or {}).get('wishlist_count'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?vivino\.com/users/(?P<username>[^/?#]+)',
            'to': 'https://api.vivino.com/users/{username}',
        }],
    },
    'Google Scholar': {
        'url_hints': ('scholar.google.com', 'scholar.google.ru'),
        'flags': ['gsc_prf_in', 'gsc_prf_il', 'gsc_rsb_st'],
        'bs': True,
        'fields': {
            'fullname': lambda x: x.find(id='gsc_prf_in').text if x.find(id='gsc_prf_in') else None,
            'bio': lambda x: x.find('div', class_='gsc_prf_il').text if x.find('div', class_='gsc_prf_il') else None,
            'image': lambda x: x.find(id='gsc_prf_pup-img')['src'] if x.find(id='gsc_prf_pup-img') else None,
            'website': lambda x: x.find(id='gsc_prf_ivh').find('a')['href'] if x.find(id='gsc_prf_ivh') and x.find(id='gsc_prf_ivh').find('a') else None,
            'interests': lambda x: ', '.join(a.text for a in x.find_all('a', class_='gsc_prf_inta')) or None,
        },
    },
    'Flipboard profile': {
        'url_hints': ('flipboard.com',),
        'flags': ['__PRELOADED_STATE__', 'authorDisplayName', 'authorUsername'],
        'regex': r'__PRELOADED_STATE__\s*=\s*(\{.*?\});\s*</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('sections', {}).get('entries', [{}])[0] if isinstance(x.get('sections', {}).get('entries'), list) and x['sections']['entries'] else {},
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('userid'),
            'username': lambda x: x.get('authorUsername'),
            'fullname': lambda x: x.get('authorDisplayName') or None,
            'bio': lambda x: x.get('authorDescription') or None,
            'image': lambda x: (x.get('authorImage') or {}).get('smallURL') or None,
            'is_verified': lambda x: x.get('isVerifiedPublisher'),
            'mastodon_url': lambda x: x.get('mastodonProfile') or None,
            'follower_count': lambda x: (x.get('metrics') or {}).get('follower'),
            'following_count': lambda x: (x.get('metrics') or {}).get('follow'),
            'articles_count': lambda x: (x.get('metrics') or {}).get('articles'),
            'magazines_count': lambda x: (x.get('metrics') or {}).get('magazineCount'),
        },
    },
    'Clubhouse profile': {
        'url_hints': ('clubhouse.com',),
        'flags': ['__NEXT_DATA__', '"num_followers":', '"user_profile_type":'],
        'regex': r'id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('props', {}).get('pageProps', {}).get('routeProps', {}),
            json.dumps,
        ],
        'fields': {
            'username': lambda x: (x.get('user') or {}).get('username'),
            'fullname': lambda x: (x.get('user') or {}).get('full_name') or None,
            'bio': lambda x: (x.get('user') or {}).get('bio') or None,
            'image': lambda x: (x.get('user') or {}).get('photo_url') or None,
            'twitter_username': lambda x: (x.get('user') or {}).get('twitter_username') or None,
            'instagram_username': lambda x: (x.get('user') or {}).get('instagram_username') or None,
            'follower_count': lambda x: x.get('num_followers'),
            'following_count': lambda x: x.get('num_following'),
        },
    },
    'Coda.io profile': {
        'url_hints': ('coda.io',),
        'flags': ['application/ld+json', '"Person"', 'coda.io/@'],
        'regex': r'<script[^>]*application/ld\+json[^>]*>\s*(\{[^<]+\})\s*</script>',
        'extract_json': True,
        'fields': {
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('description') or None,
            'image': lambda x: x.get('image') or None,
            'occupation': lambda x: x.get('jobTitle') or None,
            'company': lambda x: (x.get('worksFor') or {}).get('name') or None,
            'website': lambda x: x.get('url') or None,
        },
    },
    'Poe.com profile': {
        'url_hints': ('poe.com',),
        'flags': ['__NEXT_DATA__', '"followerCount":', '"createdBotCount":'],
        'regex': r'id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('props', {}).get('pageProps', {}).get('data', {}).get('mainQuery', {}).get('user', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('handle'),
            'fullname': lambda x: x.get('fullName') or None,
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('largeProfilePhotoUrl') or x.get('profilePhotoUrl') or None,
            'follower_count': lambda x: x.get('followerCount'),
            'following_count': lambda x: x.get('followeeCount'),
            'bots_count': lambda x: x.get('createdBotCount'),
        },
    },
    'Gumroad profile': {
        'url_hints': ('gumroad.com',),
        'flags': ['data-page=', 'creator_profile', 'Gumroad'],
        'regex': r'data-page="([^"]+)"',
        'extract_json': True,
        'transforms': [
            html.unescape,
            json.loads,
            lambda x: x.get('props', {}).get('creator_profile', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('external_id'),
            'fullname': lambda x: x.get('name') or None,
            'image': lambda x: x.get('avatar_url') or None,
            'is_verified': lambda x: x.get('is_verified'),
        },
    },
    'Mastodon HTML profile': {
        'flags': ['id="mastodon"', 'profile:username', 'initial-state'],
        'bs': True,
        'fields': {
            'username': lambda x: x.find('meta', {'property': 'profile:username'})['content'].split('@')[0] if x.find('meta', {'property': 'profile:username'}) else None,
            'fullname': lambda x: (lambda t: t['content'].split(' (@')[0] if ' (@' in t.get('content', '') else t['content'])(x.find('meta', {'property': 'og:title'})) if x.find('meta', {'property': 'og:title'}) else None,
            'bio': lambda x: x.find('meta', {'property': 'og:description'})['content'] if x.find('meta', {'property': 'og:description'}) else None,
            'image': lambda x: x.find('meta', {'property': 'og:image'})['content'] if x.find('meta', {'property': 'og:image'}) else None,
            'mastodon_id': lambda x: x.find('meta', {'property': 'profile:username'})['content'] if x.find('meta', {'property': 'profile:username'}) else None,
        },
    },
    # Recognised by the generator meta tag every Discourse instance emits; the
    # data-preloaded attribute this used to key on is gone from current versions.
    'Discourse HTML profile': {
        'flags': ['name="generator" content="Discourse', 'discourse_theme_id'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_discourse_html_profile],
        'fields': {
            'username': lambda x: x.get('username'),
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('image') or None,
        },
        'url_mutations': [
            {
                'from': r'https?://(?P<host>[^/]+)/u/(?P<username>[^/?#.]+)/summary',
                'to': 'https://{host}/u/{username}',
            },
        ],
    },
    'Mastodon API': {
        'url_hints': ('/@',),
        'flags': ['"followers_count":', '"avatar_static":', '"header_static":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('display_name') or None,
            'bio': lambda x: x.get('note') or None,
            'image': lambda x: x.get('avatar') if x.get('avatar') and '/missing.' not in x.get('avatar', '') else None,
            'image_bg': lambda x: x.get('header') if x.get('header') and '/missing.' not in x.get('header', '') else None,
            'is_locked': lambda x: x.get('locked'),
            'is_bot': lambda x: x.get('bot'),
            'follower_count': lambda x: x.get('followers_count'),
            'following_count': lambda x: x.get('following_count'),
            'posts_count': lambda x: x.get('statuses_count'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('last_status_at') or None,
        },
        'url_mutations': [
            {
                # Every Mastodon instance answers the same lookup endpoint, and the
                # /@handle route is distinctive enough to key on, so the list of 23
                # hardcoded hosts this replaced was only ever a list of the ones
                # somebody had got round to adding.
                'from': r'^https?://(?P<host>[^/?#]+)/@(?P<username>[^/?#]+)/?$',
                'to': 'https://{host}/api/v1/accounts/lookup?acct={username}',
            }
        ],
    },
    'FL.ru': {
        'url_hints': ('fl.ru',),
        'flags': ['application/ld+json', '"ProfilePage"', 'fl.ru'],
        'bs': True,
        'fields': {
            'uid': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'ID:(\d+)', x.title.text if x.title else '')),
            'username': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'/users/([^/]+)/', _fl_ld(x, 'mainEntity', 'url') or '')),
            'fullname': lambda x: _fl_ld(x, 'mainEntity', 'name'),
            'occupation': lambda x: _fl_ld(x, 'mainEntity', 'jobTitle'),
            'image': lambda x: _fl_ld(x, 'mainEntity', 'image'),
            'created_at': lambda x: _fl_ld(x, 'dateCreated'),
        },
    },
    'Manifold Markets': {
        'url_hints': ('manifold.markets',),
        'flags': ['__NEXT_DATA__', '"creatorTraders":', '"followerCountCached":'],
        'regex': r'id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: {**x.get('props', {}).get('pageProps', {}).get('user', {}),
                        '_rating': x.get('props', {}).get('pageProps', {}).get('rating'),
                        '_reviewCount': x.get('props', {}).get('pageProps', {}).get('reviewCount')},
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('avatarUrl') or None,
            'website': lambda x: x.get('website') or None,
            'twitter_username': lambda x: x.get('twitterHandle') or None,
            'discord_username': lambda x: x.get('discordHandle') or None,
            'is_bot': lambda x: x.get('isBot'),
            'is_verified': lambda x: x.get('idVerified'),
            'follower_count': lambda x: x.get('followerCountCached'),
            'created_at': lambda x: x.get('createdTime'),
            'rating': lambda x: x.get('_rating'),
            'review_count': lambda x: x.get('_reviewCount'),
        },
    },
    'VSCO': {
        'url_hints': ('vsco.co',),
        'flags': ['__PRELOADED_STATE__', 'vsco.co', '"profileImage"'],
        'regex': r'__PRELOADED_STATE__\s*=\s*(\{[\s\S]+\})\s*;?\s*</script>',
        'extract_json': True,
        'transforms': [
            lambda x: x.replace('undefined', 'null'),
            json.loads,
            lambda x: next((v.get('site', {}) for v in (x.get('sites', {}).get('siteByUsername', {}) or {}).values() if isinstance(v, dict) and 'site' in v), {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id') or x.get('userId'),
            'username': lambda x: x.get('subdomain'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('description') or None,
            'image': lambda x: x.get('profileImage') or None,
            'website': lambda x: (x.get('links', {}) or {}).get('personalUrl') or x.get('externalLink') or None,
        },
    },
    'Mojang API': {
        'url_hints': ('api.mojang.com',),
        'flags': ['"id" :', '"name" :'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('name'),
        },
    },
    'OP.GG': {
        'url_hints': ('op.gg',),
        'flags': ['op.gg/lol/summoners/', 'game_name'],
        'regex': r'\\"game_name\\":\\"(?P<username>[^\\]+)\\",\\"tagline\\":\\"(?P<opgg_tagline>[^\\]+)\\",\\"name\\":\\"(?P<opgg_summoner_name>[^\\]*)\\",\\"internal_name\\":\\"[^\\]*\\",\\"profile_image_url\\":\\"(?P<image>[^\\]+)\\",\\"level\\":(?P<opgg_level>\d+)',
        'fields': {},
    },
    'coder.social': {
        'url_hints': ('coder.social',),
        'flags': ['Coder Social</title>', 'og:site_name'],
        'bs': True,
        'fields': {
            'username': lambda x: (lambda t: t.split('|')[0].strip() if t else None)(x.title.text if x.title else None),
            'fullname': lambda x: (lambda m: m['content'].split(',')[1].strip() if ',' in m.get('content', '') else None)(x.find('meta', {'name': 'keywords'}) or {}) if x.find('meta', {'name': 'keywords'}) else None,
            'image': lambda x: (lambda i: i['src'] if i else None)(x.find('img', src=re.compile(r'avatars\.githubusercontent\.com'))),
            'location': lambda x: (lambda d: d.split('.')[-2].strip() if d and '.' in d else None)(x.find('meta', {'name': 'description'}).get('content', '') if x.find('meta', {'name': 'description'}) else None),
        },
    },
    'GOG': {
        'url_hints': ('gog.com',),
        'flags': ['profilesData.profileUser', '"games_owned"'],
        'regex': r'profilesData\.profileUser\s*=\s*(\{[^;]+\})\s*;',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('userId'),
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('avatar') or None,
            'created_at': lambda x: x.get('created_date'),
            'gog_games_owned': lambda x: (x.get('stats') or {}).get('games_owned'),
            'gog_achievements': lambda x: (x.get('stats') or {}).get('achievements'),
            'gog_hours_played': lambda x: (x.get('stats') or {}).get('hours_played'),
        },
    },
    'Kick API': {
        'url_hints': ('kick.com',),
        'flags': ['"followers_count":', '"subscriber_badges":', '"playback_url":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('user', {}).get('id'),
            'username': lambda x: x.get('user', {}).get('username'),
            'bio': lambda x: x.get('user', {}).get('bio') or None,
            'image': lambda x: x.get('user', {}).get('profile_pic') or None,
            'image_bg': lambda x: (x.get('banner_image') or {}).get('url') or None,
            'is_verified': lambda x: x.get('verified'),
            'is_banned': lambda x: x.get('is_banned'),
            'follower_count': lambda x: x.get('followers_count'),
            'instagram_username': lambda x: x.get('user', {}).get('instagram').rstrip('/').rsplit('/', 1)[-1] if x.get('user', {}).get('instagram') else None,
            'twitter_username': lambda x: x.get('user', {}).get('twitter') or None,
            'youtube_channel_id': lambda x: x.get('user', {}).get('youtube').split('/')[-1] if x.get('user', {}).get('youtube') else None,
            'discord_username': lambda x: x.get('user', {}).get('discord') or None,
            'tiktok_username': lambda x: x.get('user', {}).get('tiktok') or None,
            'facebook_username': lambda x: x.get('user', {}).get('facebook') or None,
            'created_at': lambda x: x.get('user', {}).get('email_verified_at'),
        },
    },
    'Academia.edu': {
        'url_hints': ('academia.edu',),
        'flags': ['Aedu.User.set_viewed(', 'academia.edu'],
        'regex': r'Aedu\.User\.set_viewed\(\s*(\{[^)]+\})\s*\)',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('page_name'),
            'fullname': lambda x: x.get('display_name') or None,
            'image': lambda x: x.get('photo') if x.get('has_photo') else None,
            'created_at': lambda x: x.get('created_at'),
        },
    },
    'TradingView': {
        'url_hints': ('tradingview.com',),
        'flags': ['"ssrData":', '"date_joined":', 'tradingview.com/u/'],
        'regex': r'"ssrData"\s*:\s*(\{.+?"paid_space":[^}]*\})',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('picture_url_orig') or None,
            'website': lambda x: (x.get('social_links') or {}).get('website') or None,
            'twitter_username': lambda x: (x.get('social_links') or {}).get('twitter_username') or None,
            'instagram_username': lambda x: (x.get('social_links') or {}).get('instagram_username') or None,
            'facebook_username': lambda x: (x.get('social_links') or {}).get('facebook_username') or None,
            'follower_count': lambda x: (x.get('statistics') or {}).get('followers'),
            'following_count': lambda x: (x.get('statistics') or {}).get('following'),
            'created_at': lambda x: parse_datetime(int(x['date_joined'])) if x.get('date_joined') else None,
            'latest_activity_at': lambda x: parse_datetime(int(x['last_login'])) if x.get('last_login') else None,
        },
    },
    'Geocaching': {
        'url_hints': ('geocaching.com',),
        'flags': ['geocaching.com', 'ProfileHeader_lblMemberName'],
        'bs': True,
        'fields': {
            'username': lambda x: (lambda t: t.text.strip() if t else None)(x.find(id=re.compile(r'lblMemberName'))),
            'uid': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'guid=([a-f0-9-]+)', str(x))),
            'image': lambda x: (lambda t: t['src'] if t and '/default_avatar' not in t.get('src', '') else None)(x.find(id=re.compile(r'uxProfilePhoto'))),
        },
    },
    'Rutracker': {
        'url_hints': ('rutracker.org', 'rutracker.net'),
        'flags': ['rutracker', 'avatar-img'],
        'bs': True,
        'fields': {
            'uid': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'privmsg\.php\?mode=post&(?:amp;)?u=(\d+)', str(x))),
            'username': lambda x: x.title.text.strip() if x.title else None,
            'image': lambda x: (lambda t: t.find('img')['src'] if t and t.find('img') else None)(x.find(id='avatar-img')),
            'created_at': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'Зарегистрирован.*?<b[^>]*>(\d{4}-\d{2}-\d{2})', str(x), re.DOTALL)),
            'posts_count': lambda x: (lambda m: m.group(1).replace(',', '') if m else None)(re.search(r'Сообщения.*?<b>([\d,]+)</b>', str(x), re.DOTALL)),
        },
    },
    'Weburg': {
        'url_hints': ('weburg.net',),
        'flags': ['search-item_type_persons', 'weburg.me/user/'],
        'bs': True,
        'fields': {
            'uid': lambda x: (lambda a: _search_group(r'/user/(\d+)', a.get('href', '')) if a else None)(x.find('a', class_='search-item-heading-link')),
            'username': lambda x: (lambda a: a.text.strip() if a else None)(x.find('a', class_='search-item-heading-link')),
            'image': lambda x: (lambda i: i['src'] if i else None)(x.find('img', class_='search-item-image')),
        },
    },
    'Pokemon Showdown': {
        'url_hints': ('pokemonshowdown.com',),
        'flags': ['pokemonshowdown.com', 'Joined:'],
        'regex': r'<h1>(?P<fullname>[^<]+)</h1>[\s\S]*?<em>Joined:</em>\s*(?P<created_at>[^<]+)</small>',
        'fields': {},
    },
    'ImageShack': {
        'url_hints': ('imageshack.com',),
        'flags': ['IS.start(', 'bootstrapped'],
        'regex': r'photosTotal:\s*"(?P<photos_count>\d+)",\s*username:\s*"(?P<username>[^"]+)"',
        'fields': {},
    },
    'Replit': {
        'url_hints': ('replit.com',),
        'flags': ['__NEXT_DATA__', 'apolloState', '"User:'],
        'regex': r'id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: next((v for k, v in x.get('props', {}).get('apolloState', {}).items() if k.startswith('User:')), {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullName') or None,
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('image') or None,
            'location': lambda x: x.get('location') or None,
        },
    },
    'Itch.io': {
        'url_hints': ('itch.io',),
        'flags': ['itch:path', 'itch.io'],
        'bs': True,
        'fields': {
            'uid': lambda x: (lambda m: m['content'].split('/')[-1] if m else None)(x.find('meta', {'name': 'itch:path'})),
            'fullname': lambda x: (lambda t: t['content'] if t else None)(x.find('meta', {'property': 'og:title'})),
            'created_at': lambda x: (lambda a: a['title'] if a else None)(x.find('abbr')),
        },
    },
    'Giphy': {
        'url_hints': ('giphy.com',),
        'flags': ['giphy.com/channel', 'avatar_url'],
        'regex': r'\\"display_name\\":\\"(?P<fullname>[^\\]*)\\",\\"about_bio\\":\\"(?P<bio>[^\\]*)\\",\\"avatar\\":\\"(?P<image>[^\\]+)\\"[\s\S]*?\\"is_verified\\":(?P<is_verified>true|false)[\s\S]*?\\"twitter\\":\\"(?P<twitter_username>[^\\]*)\\",\\"instagram\\":\\"(?P<instagram_username>[^\\]*)\\",\\"facebook\\":\\"(?P<facebook_username>[^\\]*)\\",\\"tiktok\\":\\"(?P<tiktok_username>[^\\]*)\\",\\"youtube\\":\\"(?P<youtube_username>[^\\]*)\\",\\"website_url\\":(?:\\"(?P<website>[^\\]*)\\"|null)',
        'fields': {},
    },
    'Wattpad HTML profile': {
        'url_hints': ('wattpad.com',),
        'flags': ['wattpad.com/user/', '"allowCrawler"', '"numStoriesPublished"'],
        'regex': r'"user\.[^"]+":\{"data":\[(\{[\s\S]+?"lastName":"[^"]*"\})\]',
        'extract_json': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('description') or None,
            'image': lambda x: x.get('avatar') or None,
            'image_bg': lambda x: x.get('backgroundUrl') or None,
            'gender': lambda x: x.get('gender') or None,
            'location': lambda x: x.get('location') or None,
            'website': lambda x: x.get('website') or None,
            'is_verified': lambda x: x.get('verified'),
            'is_private': lambda x: x.get('isPrivate'),
            'follower_count': lambda x: x.get('numFollowers'),
            'following_count': lambda x: x.get('numFollowing'),
            'posts_count': lambda x: x.get('numStoriesPublished'),
            'created_at': lambda x: x.get('createDate'),
            'facebook_username': lambda x: x.get('facebook') or None,
        },
    },
    'Venmo': {
        'url_hints': ('venmo.com',),
        'flags': ['__NEXT_DATA__', '"friendCount":', '"initials":'],
        'regex': r'id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('props', {}).get('pageProps', {}).get('user', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName') or None,
            'image': lambda x: x.get('profilePictureUrl') or None,
            'friends_count': lambda x: x.get('friendCount'),
            'is_active': lambda x: x.get('isActive'),
        },
    },
    'Tumblr blog': {
        'url_hints': ('tumblr.com',),
        'flags': ['___INITIAL_STATE___', '"blog-info"', '"uuid":"t:'],
        'regex': r'id="___INITIAL_STATE___"[^>]*>\s*([\s\S]+?)\s*</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: {
                **next((q.get('state', {}).get('data', {}) for q in x.get('queries', {}).get('queries', []) if 'blog-info' in str(q.get('queryKey', []))), {}),
                '_latest_post_ts': (x.get('PeeprRoute', {}).get('initialTimeline', {}).get('objects', [{}]) or [{}])[0].get('timestamp'),
                '_visible_posts': len(x.get('PeeprRoute', {}).get('initialTimeline', {}).get('objects', []) or []),
            },
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uuid'),
            'username': lambda x: x.get('name'),
            'fullname': lambda x: x.get('title') or None,
            'website': lambda x: x.get('url') or None,
            'image': lambda x: next((a['url'] for a in x.get('avatar', []) if a.get('width') == 512), None) or (x.get('avatar', [{}])[0].get('url') if x.get('avatar') else None),
            'image_bg': lambda x: (x.get('theme') or {}).get('headerImage') or None,
            'is_adult': lambda x: x.get('isAdult'),
            'created_at': lambda x: parse_datetime(int(x['created'])) if x.get('created') else None,
            'latest_activity_at': lambda x: parse_datetime(int(x['_latest_post_ts'])) if x.get('_latest_post_ts') else None,
            'last_posts_count': lambda x: x.get('_visible_posts'),
        },
    },
    'Drive2.ru': {
        'url_hints': ('drive2.ru',),
        'flags': ['drive2.ru', 'data-ihc-token', 'c-username'],
        'bs': True,
        'fields': {
            'uid': lambda x: (lambda m: m.group(1) if m else None)(re.search(r'data-ihc-token="p/(\d+)"', str(x))),
            'username': lambda x: (lambda l: l['href'].rstrip('/').rsplit('/', 1)[-1] if l and '/users/' in l.get('href', '') else None)(x.find('link', rel='canonical')),
            'fullname': lambda x: (lambda m: m['content'].split(',', 1)[1].rsplit('—', 1)[0].strip() if m and ',' in m.get('content', '') else None)(x.find('meta', {'property': 'yandex_recommendations_title'})),
            'bio': lambda x: (lambda m: m['content'] if m else None)(x.find('meta', {'name': 'description'})),
            'image': lambda x: (lambda m: m['content'] if m else None)(x.find('meta', {'property': 'og:image'})),
            'location': lambda x: (lambda m: m['title'] if m else None)(x.find('span', title=re.compile(r'.+,.+'))),
        },
    },
    'Lichess API': {
        'url_hints': ('lichess.org',),
        'flags': ['"perfs":', '"playTime":', '"createdAt":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('profile', {}).get('realName') or None,
            'bio': lambda x: x.get('profile', {}).get('bio') or None,
            'country_code': lambda x: x.get('profile', {}).get('flag') or None,
            'location': lambda x: x.get('profile', {}).get('location') or None,
            'is_verified': lambda x: x.get('verified'),
            'lichess_is_patron': lambda x: x.get('patron'),
            'lichess_is_tos_violation': lambda x: x.get('tosViolation'),
            'created_at': lambda x: x.get('createdAt'),
            'latest_activity_at': lambda x: x.get('seenAt'),
            'play_time_seconds': lambda x: x.get('playTime', {}).get('total'),
            'games_count': lambda x: x.get('count', {}).get('all'),
            'wins_count': lambda x: x.get('count', {}).get('win'),
            'losses_count': lambda x: x.get('count', {}).get('loss'),
            'draws_count': lambda x: x.get('count', {}).get('draw'),
            'links': lambda x: x.get('profile', {}).get('links') or None,
            'twitch_username': lambda x: ((x.get('streamer', {}).get('twitch', {}) or {}).get('channel') or '').rstrip('/').rsplit('/', 1)[-1] or None,
        },
        'url_mutations': [{
            'from': r'https?://lichess\.org/@/(?P<username>[^/?#]+)',
            'to': 'https://lichess.org/api/user/{username}',
        }],
    },
    'Hackerrank API': {
        'url_hints': ('hackerrank.com',),
        'flags': ['"model":', '"username":', '"followers_count":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x['model'],
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('short_bio') or None,
            'country': lambda x: x.get('country') or None,
            'image': lambda x: x.get('avatar') or None,
            'website': lambda x: x.get('website') or None,
            'company': lambda x: x.get('company') or None,
            'occupation': lambda x: x.get('job_title') or None,
            'school': lambda x: x.get('school') or None,
            'created_at': lambda x: x.get('created_at'),
            'follower_count': lambda x: x.get('followers_count'),
            'is_admin': lambda x: x.get('is_admin'),
            'is_deleted': lambda x: x.get('deleted'),
            'linkedin_username': lambda x: (x.get('linkedin_url') or '').rstrip('/').rsplit('/', 1)[-1] or None,
            'github_username': lambda x: (x.get('github_url') or '').rstrip('/').rsplit('/', 1)[-1] or None,
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?hackerrank\.com/(?:profile/)?(?P<username>[^/?#]+)',
            'to': 'https://www.hackerrank.com/rest/contests/master/hackers/{username}/profile',
        }],
    },
    'Kongregate API': {
        'url_hints': ('kongregate.com',),
        'flags': ['"user_data":', '"profile_data":', '"badge_count":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('user_data', {}).get('id'),
            'username': lambda x: x.get('user_data', {}).get('username'),
            'image': lambda x: x.get('user_data', {}).get('avatar_url') or None,
            'level': lambda x: x.get('user_data', {}).get('level'),
            'points': lambda x: x.get('user_data', {}).get('points'),
            'is_developer': lambda x: x.get('user_data', {}).get('developer'),
            'is_moderator': lambda x: x.get('user_data', {}).get('moderator'),
            'is_admin': lambda x: x.get('user_data', {}).get('admin'),
            'is_premium': lambda x: x.get('user_data', {}).get('premium'),
            'is_banned': lambda x: x.get('user_data', {}).get('banned'),
            'facebook_uid': lambda x: x.get('user_data', {}).get('facebook_uid'),
            'bio': lambda x: x.get('profile_data', {}).get('about') or None,
            'location': lambda x: x.get('profile_data', {}).get('location') or None,
            'created_at': lambda x: x.get('profile_data', {}).get('created_at'),
            'friends_count': lambda x: x.get('profile_data', {}).get('friend_count'),
            'badge_count': lambda x: x.get('profile_data', {}).get('badge_count'),
            'comments_count': lambda x: x.get('profile_data', {}).get('comment_count'),
        },
        'url_mutations': [{
            'from': r'https?://(?:www\.)?kongregate\.com/accounts/(?P<username>[^/?#.]+)',
            'to': 'https://www.kongregate.com/accounts/{username}.json',
        }],
    },
    'WordPress.com site API': {
        'url_hints': ('wordpress.com', 'public-api.wordpress.com'),
        'flags': ['"jetpack":', '"subscribers_count":', '"is_private":'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('ID'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('description') or None,
            'website': lambda x: x.get('URL') or None,
            'image': lambda x: (x.get('icon') or {}).get('img') or None,
            'follower_count': lambda x: x.get('subscribers_count'),
            'is_private': lambda x: x.get('is_private'),
            'is_deleted': lambda x: x.get('is_deleted'),
        },
        'url_mutations': [{
            'from': r'https?://(?P<username>[^/?#.]+)\.wordpress\.com/?',
            'to': 'https://public-api.wordpress.com/rest/v1.1/sites/{username}.wordpress.com',
        }],
    },
    'Codecademy profile': {
        'url_hints': ('codecademy.com',),
        'flags': ['__NEXT_DATA__', '"profile":', '"profileImageUrl":', '"proGold":'],
        'regex': r'id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('props', {}).get('pageProps', {}).get('profile', {}),
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('bio') or None,
            'image': lambda x: x.get('profileImageUrl') or None,
            'is_pro': lambda x: x.get('pro'),
            'codecademy_is_pro_gold': lambda x: x.get('proGold'),
            'is_private': lambda x: True if x.get('__typename') == 'PrivateUser' else None,
        },
    },
    'About.me profile': {
        'url_hints': ('about.me',),
        'flags': ['about.me', 'aboutme_prod:page', 'application/ld+json'],
        'bs': True,
        'fields': {
            'fullname': lambda x: _fl_ld(x, 'name'),
            'bio': lambda x: _fl_ld(x, 'description'),
            'website': lambda x: _fl_ld(x, 'url'),
            'image': lambda x: _fl_ld(x, 'image', 'url'),
        },
    },
    'Fur Affinity profile': {
        'url_hints': ('furaffinity.net',),
        'flags': ['Fur Affinity', 'og:title', 'Userpage of'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'/user/([^/?#]+)/?'),
            'fullname': lambda x: _meta_re(x, 'og:title', r'Userpage of\s+(.+?)\s+--'),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Pikabu profile': {
        'url_hints': ('pikabu.ru',),
        'flags': ['pikabu.ru', 'data-user-id=', 'profile__nick'],
        'bs': True,
        'fields': {
            'uid': lambda x: (lambda t: t.get('data-user-id') if t else None)(x.find(attrs={'data-user-id': True})),
            'username': lambda x: _meta_re(x, 'og:url', r'/@([^/?#]+)'),
            'image': lambda x: _meta(x, 'og:image') or None,
        },
    },
    'Codepen profile': {
        'url_hints': ('codepen.io',),
        'flags': ['codepen.io', 'og:url', 'CodePen'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'codepen\.io/([^/?#]+)'),
            'fullname': lambda x: _meta_re(x, 'og:title', r'^(.+?)\s+on CodePen$'),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Letterboxd profile': {
        'url_hints': ('letterboxd.com',),
        'flags': ['letterboxd.com', 'og:url', 'Letterboxd'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'letterboxd\.com/([^/?#]+)/?'),
            'fullname': lambda x: _meta_re(x, 'og:title', r'^(.+?)(?:’s|\'s)\s+profile$'),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Gitee profile': {
        'url_hints': ('gitee.com',),
        'flags': ['Gitee.com', 'og:url', 'gon.info'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:title', r'\(([^)]+)\)'),
            'fullname': lambda x: _meta_re(x, 'og:title', r'^(.+?)\s*\('),
            'image': lambda x: _meta(x, 'og:image'),
            'bio': lambda x: _meta(x, 'og:description'),
        },
    },
    'Slack workspace': {
        'url_hints': ('slack.com',),
        'flags': ['slack.com', 'og:url', 'team_id'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'https?://([^./]+)\.slack\.com'),
            'fullname': lambda x: _meta(x, 'og:title'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Instructables member': {
        'url_hints': ('instructables.com',),
        'flags': ['Instructables', 'og:type', '/member/'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'/member/([^/?#]+)/?'),
            'fullname': lambda x: _meta(x, 'og:title'),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Envato Author profile': {
        'url_hints': (
            'themeforest.net', 'codecanyon.net', 'audiojungle.net',
            'graphicriver.net', 'photodune.net', 'videohive.net', '3docean.net',
        ),
        'flags': ['profile on', 'envato', '/user/'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'/user/([^/?#]+)'),
            'fullname': lambda x: _meta_re(x, 'og:title', r"^(.+?)(?:'s|&#39;s)\s+profile on"),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
            'envato_marketplace': lambda x: _meta_re(x, 'og:title', r"profile on (\S+)$"),
        },
    },
    'Kwork freelancer': {
        'url_hints': ('kwork.ru', 'kwork.com'),
        'flags': ['Kwork', '<title>', '/user/'],
        'bs': True,
        'fields': {
            'username': lambda x: (lambda t: _search_group(r'\(([^)]+)\)', t.text) if t else None)(x.find('title')),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Freesound user': {
        'url_hints': ('freesound.org',),
        'flags': ['freesound.org', '/people/', 'Freesound'],
        'bs': True,
        'fields': {
            'username': lambda x: (lambda a: _search_group(r'/people/([^/?#]+)/', a.get('href', '')) if a else None)(x.find('a', title=re.compile(r'^Username:'))),
            'fullname': lambda x: (lambda h: h.get_text(strip=True) if h else None)(x.find('h1')),
        },
    },
    'Star Citizen citizen': {
        'url_hints': ('robertsspaceindustries.com',),
        'flags': ['robertsspaceindustries', 'UEE Citizen Record', 'Handle name'],
        'bs': True,
        'fields': {
            'uid': lambda x: _sc_value(x, 'UEE Citizen Record', strip='#'),
            'username': lambda x: _sc_value(x, 'Handle name'),
            'created_at': lambda x: _sc_value(x, 'Enlisted'),
            'location': lambda x: _sc_value(x, 'Location'),
            'sc_organization_rank': lambda x: _sc_value(x, 'Organization rank'),
            'sc_sid': lambda x: _sc_value(x, 'Spectrum Identification (SID)'),
            'sc_fluency': lambda x: _sc_value(x, 'Fluency'),
        },
    },
    'Dribbble profile': {
        'url_hints': ('dribbble.com',),
        'flags': ['dribbble.com', 'og:type', 'Dribbble', 'profile'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'dribbble\.com/([^/?#]+)'),
            'fullname': lambda x: _meta(x, 'og:title'),
            'bio': lambda x: _meta(x, 'description', tag_attr='name'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Depop shop': {
        'url_hints': ('depop.com',),
        'flags': ['depop.com', 'og:url', 'Depop'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'depop\.com/([^/?#]+)/?'),
            'fullname': lambda x: _meta_re(x, 'og:title', r"^(.+?)(?:’s|'s)\s+Shop"),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'ModDB member': {
        'url_hints': ('moddb.com',),
        'flags': ['moddb.com', '/members/', 'ModDB'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'/members/([^/?#]+)'),
            'fullname': lambda x: _meta(x, 'og:title'),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Xbox Gamertag': {
        'url_hints': ('xboxgamertag.com',),
        'flags': ['Xbox Gamertag', 'Xbox Live Profile'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'description', r"^(.+?)(?:’s|'s)\s+Xbox Live Profile", tag_attr='name'),
            'fullname': lambda x: _meta_re(x, 'description', r"^(.+?)(?:’s|'s)\s+Xbox Live Profile", tag_attr='name'),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'DonationAlerts streamer': {
        'url_hints': ('donationalerts.com',),
        'flags': ['donationalerts.com', 'DonationAlerts', '/r/'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'donationalerts\.com/r/([^/?#]+)'),
            'image': lambda x: (lambda v: v if v and 'da_logo' not in v else None)(_meta(x, 'og:image')),
        },
    },
    'CCM profile': {
        'url_hints': ('ccm.net',),
        'flags': ['ccm.net', "'s profile - CCM", '/profile/user/'],
        'bs': True,
        'fields': {
            'username': lambda x: (lambda t: _search_group(r"^(.+?)(?:’s|'s)\s+profile - CCM$", t.text) if t else None)(x.find('title')),
            'image': lambda x: _meta(x, 'og:image'),
        },
    },
    'Wikidot user': {
        'url_hints': ('wikidot.com',),
        'flags': ['Wikidot', 'profile-title', 'profile-box'],
        'bs': True,
        'fields': {
            'username': lambda x: (lambda t: t.get_text(strip=True) if t else None)(x.find(class_='profile-title')),
            'gender': lambda x: _wikidot_field(x, 'Gender'),
            'website': lambda x: _wikidot_field(x, 'Website'),
            'created_at': lambda x: _wikidot_field(x, 'Wikidot user since'),
            'wikidot_account_type': lambda x: _wikidot_field(x, 'Account type'),
            'karma': lambda x: _wikidot_field(x, 'Karma level'),
        },
    },
    'Couchsurfing person': {
        'url_hints': ('couchsurfing.com',),
        'flags': ['couchsurfing.com', 'Couchsurfing', '/people/'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'/people/([^/?#]+)'),
            'fullname': lambda x: (lambda v: v if v and v.lower() != 'couchsurfing' else None)(_meta(x, 'og:title')),
            'bio': lambda x: (lambda v: v if v and 'Couchsurfers share their homes' not in (v or '') else None)(_meta(x, 'og:description')),
            'image': lambda x: (lambda v: v if v and 'og_image-' not in (v or '') else None)(_meta(x, 'og:image')),
        },
    },
    'ReverbNation artist': {
        'url_hints': ('reverbnation.com',),
        'flags': ['reverbnation.com', 'ReverbNation', 'og:type'],
        'bs': True,
        'fields': {
            'username': lambda x: _meta_re(x, 'og:url', r'reverbnation\.com/([^/?#]+)'),
            'fullname': lambda x: _meta_re(x, 'og:title', r'^(.+?)(?:\s*\|\s*)'),
            'bio': lambda x: _meta(x, 'og:description'),
            'image': lambda x: (lambda v: v if v and 'rn-logo' not in (v or '') else None)(_meta(x, 'og:image')),
        },
    },
    # XenForo has no public API — everything comes off the member page, and one
    # scheme covers every instance of it.
    'XenForo': {
        'flags': ['data-user-id="', 'members/'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_xenforo_profile],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('image'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
            'posts_count': lambda x: x.get('posts_count'),
            'xenforo_points': lambda x: x.get('xenforo_points'),
        },
    },
    'Lemmy API': {
        'flags': ['"person_view"', '"person"', '"actor_id"', '"counts"', '"published"'],
        'regex': r'^\s*(\{[\s\S]+\})\s*$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: (x.get('person_view') or {}).get('person') or {},
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('name'),
            'fullname': lambda x: x.get('display_name'),
            'bio': lambda x: x.get('bio'),
            'image': lambda x: x.get('avatar'),
            'created_at': lambda x: x.get('published'),
        },
        'url_hints': ('/u/', '/api/v3/user'),
        'url_mutations': [{
            # v3 only: other versions are not silently assumed to be compatible.
            'from': r'^(?P<base>https?://[^/?#]+)/u/(?P<username>[A-Za-z0-9_-]+(?:@[A-Za-z0-9.-]+(?::[0-9]+)?)?)(?:/?(?:[?#].*)?)$',
            'to': '{base}/api/v3/user?username={username}',
        }],
    },
    'Misskey API': {
        # POST /api/users/show; forks (Sharkey, Firefish, CherryPick) answer with the same keys
        'flags': ['"notesCount"', '"isCat"', '"avatarUrl"'],
        'regex': r'^\s*(\{[\s\S]+\})\s*$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('name') or None,
            'bio': lambda x: x.get('description') or None,
            'image': lambda x: x.get('avatarUrl'),
            'image_bg': lambda x: x.get('bannerUrl'),
            'location': lambda x: x.get('location') or None,
            'birthday': lambda x: x.get('birthday'),
            'links': lambda x: [
                f['value'] for f in x.get('fields') or []
                if isinstance(f, dict) and str(f.get('value', '')).startswith(('http://', 'https://'))
            ] or None,
            'is_bot': lambda x: x.get('isBot'),
            'is_locked': lambda x: x.get('isLocked'),
            'is_suspended': lambda x: x.get('isSuspended'),
            'follower_count': lambda x: x.get('followersCount'),
            'following_count': lambda x: x.get('followingCount'),
            'posts_count': lambda x: x.get('notesCount'),
            'created_at': lambda x: x.get('createdAt'),
            'updated_at': lambda x: x.get('updatedAt'),
        },
    },
    'NodeBB API': {
        'flags': ['"userslug"', '"joindate"', '"postcount"', '"icon:bgColor"', '"email:confirmed"'],
        'regex': r'^\s*(\{[\s\S]+\})\s*$',
        'extract_json': True,
        'transforms': [_nodebb_profile],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('picture'),
            'created_at': lambda x: parse_datetime(x.get('joindate')),
            'latest_activity_at': lambda x: parse_datetime(x.get('lastonline')),
            'posts_count': lambda x: x.get('postcount'),
            'follower_count': lambda x: x.get('followerCount'),
            'following_count': lambda x: x.get('followingCount'),
        },
        'url_hints': ('/user/',),
        'url_mutations': [{
            # Profile URLs contain a userslug, which need not equal the username.
            # Use the slug endpoint rather than /api/user/username/<slug>. Preserve
            # the scheme and installation path, and do not mutate API URLs again.
            'from': r'^(?P<base>https?://[^/?#]+(?:/(?!api(?:/|$))[^/?#]+)*?)/user/'
                    r'(?P<userslug>[^/?#]+)(?:/|$|[?#])',
            'to': '{base}/api/user/{userslug}',
        }],
    },
    'phpBB': {
        'url_hints': ('memberlist.php', 'search.php?author='),
        'flags': ['id="phpbb"', 'memberlist.php?mode=viewprofile'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_phpbb_profile],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'created_at': lambda x: x.get('created_at'),
            'posts_count': lambda x: x.get('posts_count'),
            'website': lambda x: x.get('website'),
            'last_posts_count': lambda x: x.get('last_posts_count'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
            'forums': lambda x: x.get('forums'),
            'topics': lambda x: x.get('topics'),
        },
    },
    'Gitea / Forgejo': {
        # self-hosted, so there is no single host to hint at; these are the names
        # instances most often carry (gitea.com, codeberg.org, code.*, git.*)
        'url_hints': ('gitea', 'forgejo', 'codeberg', 'code.', 'git.'),
        'flags': ['id="profile-avatar-card"', 'appSubUrl', '?tab=followers'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_gitea_profile],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'created_at': lambda x: x.get('created_at'),
            'follower_count': lambda x: x.get('follower_count'),
            'following_count': lambda x: x.get('following_count'),
        },
    },
    'Gitea 1.21 and older': {
        # no url_hints: the instances are self-hosted under any name. Listed after
        # 'Gitea / Forgejo', which keeps every page that has #profile-avatar-card
        'flags': ['<span class="username text center">', 'property="og:type" content="profile"'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_gitea_legacy_profile],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'created_at': lambda x: x.get('created_at'),
            'location': lambda x: x.get('location'),
            'website': lambda x: x.get('website'),
            'follower_count': lambda x: x.get('follower_count'),
            'following_count': lambda x: x.get('following_count'),
        },
    },
    'bbPress': {
        # a WordPress plugin, so the forum lives wherever the site keeps it;
        # these are the path pieces bbPress itself puts in a profile URL
        'url_hints': ('/forums/users/', '/forums/profile/', 'bbpress'),
        'flags': ['bbpress-forums', 'bbp-user-profile'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_bbpress_profile],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'created_ago': lambda x: x.get('created_ago'),
            'created_at': lambda x: x.get('created_at'),
            'role': lambda x: x.get('role'),
            'topics_count': lambda x: x.get('topics_count'),
            'replies_count': lambda x: x.get('replies_count'),
            'bio': lambda x: x.get('bio'),
        },
    },
    'BuddyPress': {
        # a WordPress plugin; /members/ is the path BuddyPress itself uses
        'url_hints': ('/members/', 'buddypress'),
        'flags': ['buddypress', '/members/', '-avatar avatar-'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_buddypress_profile],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
        },
    },
    'Vanilla': {
        'url_hints': ('/profile/', 'vanillaforums'),
        'flags': ['gdn.meta', 'Section-Profile'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_vanilla_profile],
        'fields': {
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('image'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
            'visits_count': lambda x: x.get('visits_count'),
            'points': lambda x: x.get('points'),
            'role': lambda x: x.get('role'),
        },
    },
    'BuyMeACoffee API': {
        'url_hints': ('buymeacoffee.com',),
        'flags': ['"project_slug"', '"profile_full_name"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [
            json.loads,
            lambda x: x.get('data') or {},
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('fk_user_id'),
            'username': lambda x: x.get('project_slug'),
            'fullname': lambda x: (x.get('profile') or {}).get('profile_full_name') or x.get('project_editor_name'),
            'bio': lambda x: x.get('project_description_small') or x.get('project_description') or None,
            'image': lambda x: (x.get('profile') or {}).get('profile_picture_url'),
            'country_code': lambda x: (x.get('profile') or {}).get('profile_country') or None,
            'website': lambda x: x.get('project_website') or None,
            'twitter_username': lambda x: x.get('project_twitter_handle') or None,
            'follower_count': lambda x: x.get('followers_count'),
            'posts_count': lambda x: x.get('posts_count'),
            'created_at': lambda x: (x.get('attributes') or {}).get('created_at'),
            'is_verified': lambda x: (x.get('profile') or {}).get('profile_is_verified'),
        },
    },
    'Tweakers profile': {
        'url_hints': ('tweakers.net',),
        'flags': ['class="galleryHeading"', 'Profiel - Tweakers</title>'],
        'bs': True,
        'fields': {
            'uid': lambda x: _search_group(r'/gallery/(\d+)/', x.select_one('.galleryHeading a.thumb')['href']),
            'username': lambda x: x.select_one('.memberInfo h1').get_text(strip=True),
            'fullname': lambda x: _tweakers_text(x, 'Naam'),
            'image': lambda x: x.select_one('.galleryHeading a.thumb img')['src'],
            'role': lambda x: x.select_one('.memberInfo p.crewLabel').get_text(strip=True),
            'created_at': lambda x: _tweakers_registered(x, 0),
            'updated_at': lambda x: _tweakers_registered(x, 1),
            'birthday': lambda x: _nl_date(_tweakers_text(x, 'Geboortedatum')),
            'location': lambda x: _tweakers_text(x, 'Woonplaats'),
            'occupation': lambda x: _tweakers_text(x, 'Beroep'),
            'education': lambda x: _tweakers_text(x, 'Opleiding'),
            'website': lambda x: _tweakers_cell(x, 'Homepage').find('a')['href'],
            'comments_count': lambda x: _tweakers_count(x, 'Aantal reacties'),
            'posts_count': lambda x: _tweakers_count(x, 'Forumreacties'),
            'views_count': lambda x: _tweakers_count(x, 'Profielviews'),
            'karma': lambda x: _tweakers_count(x, 'Karma'),
            'tweakers_karma_status': lambda x: _tweakers_text(x, 'Karmastatus'),
            'tweakers_subscription': lambda x: _tweakers_text(x, 'Abonnement'),
            'latest_activity_at': lambda x: _nl_date(_tweakers_text(x, 'Laatste reactie')),
        },
        # Without an authId cookie every page 302s to the DPG Media consent
        # wall; any UUID passes it (a real privacygate-confirm sets one).
        'url_mutations': [{
            'from': r'https?://(?:www\.)?tweakers\.net/gallery/(?P<username>[^/?#]+)',
            'to': 'https://tweakers.net/gallery/{username}/',
            'headers': {'Cookie': 'authId=00000000-0000-4000-8000-000000000000'},
        }],
    },


    'SMF profile': {
        'url_hints': ('action=profile',),
        'flags': ['id="basicinfo"', 'id="detailedinfo"', 'action=profile;area=showposts;u='],
        'bs': True,
        'fields': {
            'uid': lambda x: _search_group(r'area=showposts;u=(\d+)', x.find('a', href=re.compile(r'area=showposts;u=\d+'))['href']),
            'username': lambda x: x.select_one('#basicinfo .username h4').find(string=True, recursive=False).strip(),
            'role': lambda x: x.select_one('#basicinfo .username .position').get_text(strip=True) or None,
            'image': lambda x: x.select_one('#basicinfo img.avatar')['src'],
            'website': _smf_website,
            'links': lambda x: _smf_links(x) or None,
            'posts_count': _smf_posts,
            'created_at': lambda x: _smf_dates(x)[0],
            'latest_activity_at': lambda x: _smf_dates(x)[1],
        },
    },
    'Invision findMember API': {
        'url_hints': ('controller=ajax&do=findMember',),
        'flags': ['[{"id":', '"value":"', '"extra":"', '"photo":"'],
        # the id is a string in IPS 4.x and a number in later versions
        'regex': r'^\s*(\[\{"id":"?\d+"?,"value":[\s\S]*\])\s*$',
        'extract_json': True,
        'transform_needs_url': True,
        'transforms': [
            lambda x, url: _searched_member(x, url, 'value', 'input'),
        ],
        'fields': {
            'uid': lambda x: str(x['id']) if x.get('id') is not None else None,
            'username': lambda x: x.get('value'),
            'role': lambda x: html.unescape(re.sub(r'<[^>]+>', '', x.get('extra') or '')).strip() or None,
            # members without a picture get a letter avatar (data: URI) or the default photo
            'image': lambda x: x.get('photo') if (x.get('photo') or '').startswith('http')
            and '_default_photo.' not in x['photo'] else None,
        },
    },
    'MyBB get_users API': {
        'url_hints': ('xmlhttp.php?action=get_users',),
        'flags': ['[{"uid":"', '"id":"', '"text":"'],
        'regex': r'^\s*(\[\{"uid":"\d+","id":[\s\S]*\])\s*$',
        'extract_json': True,
        'transform_needs_url': True,
        'transforms': [
            lambda x, url: _searched_member(x, url, 'id', 'query'),
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('id'),
        },
    },
    'Flarum user': {
        'flags': ['flarum', '"apiDocument"', '"type":"users"'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _flarum_page_user,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('displayName') if x.get('displayName') != x.get('username') else None,
            'image': lambda x: x.get('avatarUrl'),
            'bio': lambda x: x.get('bio'),
            'created_at': lambda x: x.get('joinTime'),
            'latest_activity_at': lambda x: x.get('lastSeenAt'),
            'posts_count': lambda x: x.get('commentCount'),
            'topics_count': lambda x: x.get('discussionCount'),
            'follower_count': lambda x: x.get('followerCount'),
            'following_count': lambda x: x.get('followingCount'),
            'views_count': lambda x: x.get('profileViewsCount'),
            'groups': lambda x: x.get('groups'),
        },
    },
    # phpBB has no public API either. One scheme reads the three pages a board
    # answers about a member: the member list filtered by name, the author
    # search, and the profile itself.
    'Discuz! space': {
        'url_hints': ('mod=space',),
        'flags': ['mod=space&', 'mod=spacecp&', 'id="a_sendpm_'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _discuz_space,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('image'),
            'friends_count': lambda x: x.get('friends_count'),
            'replies_count': lambda x: x.get('replies_count'),
            'topics_count': lambda x: x.get('topics_count'),
            'groups': lambda x: x.get('groups'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
        },
    },
    'phpBB (subsilver2)': {
        'url_hints': ('memberlist.php',),
        'flags': ['memberlist.php?mode=viewprofile', '<tr class="row', 'ucp.php'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _phpbb_subsilver_member,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'created_at': lambda x: x.get('created_at'),
            'posts_count': lambda x: x.get('posts_count'),
            'role': lambda x: x.get('role'),
            'website': lambda x: x.get('website'),
        },
    },
    'Partyflock user': {
        'url_hints': ('partyflock.nl',),
        'flags': ['partyflock', '<h1 itemprop="name"', 'class="field">Lid sinds'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _partyflock_user,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'city': lambda x: x.get('city'),
            'location': lambda x: x.get('location'),
            'country': lambda x: x.get('country'),
            'gender': lambda x: x.get('gender'),
            'created_at': lambda x: x.get('created_at'),
            'status': lambda x: x.get('status'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
            'partyflock_events_count': lambda x: x.get('partyflock_events_count'),
        },
    },
    'YouNow broadcast info API': {
        'url_hints': ('api.younow.com',),
        'flags': ['"errorCode"', '"userId"', '"errorMsg"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('userId'),
            'username': lambda x: x.get('profile') or x.get('username'),
        },
    },
    'Newsifier user': {
        'flags': ['newsifier', '"ProfilePage"', 'initialComments'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _newsifier_user,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('image'),
            'likes_count': lambda x: x.get('likes_count'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
            'links': lambda x: x.get('links'),
        },
    },
    'Pepper user': {
        'flags': ['window.__INITIAL_STATE__', '"userStats"', 'user.profile.show'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _pepper_user,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'image': lambda x: x.get('image'),
            'role': lambda x: x.get('role'),
            'created_at': lambda x: x.get('created_at'),
            'is_private': lambda x: x.get('is_private'),
            'pepper_deals_count': lambda x: x.get('pepper_deals_count'),
            'comments_count': lambda x: x.get('comments_count'),
            'likes_count': lambda x: x.get('likes_count'),
            'follower_count': lambda x: x.get('follower_count'),
            'badge_count': lambda x: x.get('badge_count'),
        },
    },
    'Discogs user page': {
        'url_hints': ('discogs.com/user/',),
        'flags': ['id="user_header"', 'class="profile_username', 'st.discogs.com'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_discogs_user, json.dumps],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'is_employee': lambda x: x.get('is_employee'),
            'image': lambda x: x.get('image'),
            'image_bg': lambda x: x.get('image_bg'),
            'location': lambda x: x.get('location'),
            'created_at': lambda x: x.get('created_at'),
            'website': lambda x: x.get('website'),
            'bio': lambda x: x.get('bio'),
            'discogs_contributions_count': lambda x: x.get('discogs_contributions_count'),
            'discogs_collection_count': lambda x: x.get('discogs_collection_count'),
            'discogs_wantlist_count': lambda x: x.get('discogs_wantlist_count'),
            'discogs_images_count': lambda x: x.get('discogs_images_count'),
            'discogs_lists_count': lambda x: x.get('discogs_lists_count'),
        },
    },
    'Bandcamp fan': {
        'url_hints': ('bandcamp.com',),
        'flags': ['id="pagedata"', '&quot;fan_data&quot;', 'bcbits.com'],
        'regex': r'id="pagedata" data-blob="([^"]+)"',
        'extract_json': True,
        'transforms': [_bandcamp_fan, json.dumps],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'bio': lambda x: x.get('bio'),
            'location': lambda x: x.get('location'),
            'website': lambda x: x.get('website'),
            'image': lambda x: x.get('image'),
            'follower_count': lambda x: x.get('follower_count'),
            'following_count': lambda x: x.get('following_count'),
            'bandcamp_following_artists_count': lambda x: x.get('bandcamp_following_artists_count'),
            'bandcamp_collection_count': lambda x: x.get('bandcamp_collection_count'),
            'bandcamp_wishlist_count': lambda x: x.get('bandcamp_wishlist_count'),
            'interests': lambda x: x.get('interests'),
        },
    },
    'OpenStreetMap user': {
        'url_hints': ('openstreetmap.org/user/',),
        # 429 for a browser User-Agent sent by a non-browser client
        'request_hosts': ('openstreetmap.org',),
        'request_headers': {'User-Agent': BOT_USER_AGENT},
        'flags': ['<body class="users users-show"', 'class="content-heading', 'heatmap'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_osm_user, json.dumps],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'role': lambda x: x.get('role'),
            'image': lambda x: x.get('image'),
            'bio': lambda x: x.get('bio'),
            'links': lambda x: x.get('links'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
            'edit_count': lambda x: x.get('edit_count'),
            'osm_notes_count': lambda x: x.get('osm_notes_count'),
            'osm_traces_count': lambda x: x.get('osm_traces_count'),
            'posts_count': lambda x: x.get('posts_count'),
            'comments_count': lambda x: x.get('comments_count'),
        },
    },
    'Pexels user': {
        'url_hints': ('pexels.com',),
        'flags': ['__NEXT_DATA__', '"approved_uploads_last_30_days"', 'pexels.com'],
        'regex': r'<script id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [_pexels_user, json.dumps],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'bio': lambda x: x.get('bio'),
            'location': lambda x: x.get('location'),
            'website': lambda x: x.get('website'),
            'instagram_username': lambda x: x.get('instagram_username'),
            'twitter_username': lambda x: x.get('twitter_username'),
            'links': lambda x: x.get('links'),
            'image': lambda x: x.get('image'),
            'is_employee': lambda x: x.get('is_employee'),
            'follower_count': lambda x: x.get('follower_count'),
            'following_count': lambda x: x.get('following_count'),
            'photos_count': lambda x: x.get('photos_count'),
            'posts_count': lambda x: x.get('posts_count'),
            'views_count': lambda x: x.get('views_count'),
        },
    },
    'Kickstarter profile': {
        'url_hints': ('kickstarter.com/profile/',),
        'flags': ['<meta property="kickstarter:name"', 'NS_users__profile'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_kickstarter_profile, json.dumps],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'kickstarter_backed_count': lambda x: x.get('kickstarter_backed_count'),
            'badges_list': lambda x: x.get('badges_list'),
        },
    },
    'DigitalOcean Community profile': {
        'url_hints': ('digitalocean.com/community/users/',),
        'flags': ['"ProfilePage"', '"agentInteractionStatistic"', 'digitalocean.com'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_digitalocean_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'username', 'fullname', 'bio', 'image', 'links', 'created_at', 'updated_at', 'posts_count',
            'digitalocean_questions_count', 'answers_count', 'comments_count')},
    },
    'Figma Community profile': {
        'url_hints': ('figma.com/@',),
        # people are a #person, organisations (@figma) an #organization; both
        # pages hang off the community site node
        'flags': ['"ProfilePage"', 'figma.com/@', 'figma.com/community#website'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_figma_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'username', 'fullname', 'bio', 'image', 'links', 'is_organization')},
    },
    'DEV Community profile': {
        'url_hints': ('dev.to/',),
        'flags': ['"@type":"Person"', 'profile-header__meta', 'media2.dev.to'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_dev_to_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'username', 'fullname', 'bio', 'image', 'location', 'created_at',
            'twitter_username', 'github_username', 'links')},
    },
    'Strava athlete': {
        'url_hints': ('strava.com/athletes/',),
        'flags': ['__NEXT_DATA__', '"athlete":{', '"profileVisibilitySetting"'],
        'regex': r'<script id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [_strava_athlete, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'fullname', 'image', 'location', 'country', 'city', 'strava_subscription', 'is_private')},
    },
    'note profile': {
        'url_hints': ('note.com/',),
        'flags': ['"ProfilePage"', 'https://note.com/', 'st-note.com'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_note_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'username', 'fullname', 'bio', 'image', 'created_at', 'twitter_username', 'links')},
    },
    'Ultimate Guitar profile': {
        'url_hints': ('ultimate-guitar.com/u/',),
        'flags': ['"ProfilePage"', 'ultimate-guitar.com', '"InteractionCounter"'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_ultimate_guitar_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'username', 'fullname', 'created_at', 'updated_at', 'follower_count')},
    },
    'Laracasts profile': {
        'url_hints': ('laracasts.com/@',),
        'flags': ['data-page="app"', '"Profiles\\/Show"', '"profileUser"'],
        'regex': r'<script data-page="app" type="application/json">([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [_laracasts_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'username', 'fullname', 'bio', 'image', 'location', 'website', 'twitter_username', 'github_username', 'company', 'occupation', 'is_looking_for_job', 'level', 'points', 'achievement_count', 'created_ago', 'replies_count', 'favorites_count')},
    },
    'Genius user': {
        'url_hints': ('genius.com/',),
        'flags': ['data-preload_data=', 'profile_identity', 'images.genius.com'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_genius_user, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'username', 'fullname', 'bio', 'image', 'image_bg', 'role', 'is_verified', 'reputation', 'follower_count', 'following_count', 'genius_annotations_count', 'comments_count', 'posts_count', 'answers_count')},
    },
    'Speaker Deck profile': {
        'url_hints': ('speakerdeck.com/',),
        'flags': ['class="nav profile-meta', 'speakerdeck'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_speakerdeck_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'username', 'fullname', 'is_pro', 'image', 'bio', 'website', 'posts_count', 'following_count', 'follower_count',
            'favorites_count')},
    },
    'HackerOne profile': {
        'url_hints': ('hackerone.com/',),
        # the page is an empty shell for the JS app; only the meta tags are filled in
        'flags': ['content="HackerOne profile - ', 'controller_users action_show'],
        'regex': r'og:title" content="HackerOne profile - (?P<username>[^"]+)"[\s\S]*?og:description" content="\s*(?P<bio>[^"]*)"[\s\S]*?og:image" content="(?P<image>[^"]+)"',
        'fields': {},
    },
    'crates.io user API': {
        'url_hints': ('crates.io/api/v1/users/',),
        'flags': ['"github_username_matches"', '"login"'],
        'regex': r'^(\{[\s\S]+\})$',
        'extract_json': True,
        'transforms': [json.loads, lambda x: x.get('user') or {}, json.dumps],
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('login'),
            'fullname': lambda x: x.get('name'),
            'image': lambda x: x.get('avatar'),
            'github_username': lambda x: _search_group(r'^https://github\.com/([^/?#]+)$', x.get('url') or ''),
        },
        'url_mutations': [{
            'from': r'https?://crates\.io/users/(?P<username>[^/?#]+)',
            'to': 'https://crates.io/api/v1/users/{username}',
        }],
    },
    'MusicBrainz editor': {
        'url_hints': ('musicbrainz.org/user/',),
        'flags': ['<table class="profileinfo"', 'static.metabrainz.org'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_musicbrainz_editor, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'username', 'role', 'gender', 'location', 'created_at', 'website', 'bio', 'languages', 'follower_count', 'image', 'edit_count')},
    },
    'Speedrun.com user': {
        'url_hints': ('speedrun.com/users/',),
        'flags': ['__NEXT_DATA__', '"userSocialConnectionList"', '"userStats"'],
        'regex': r'<script id="__NEXT_DATA__"[^>]*>([\s\S]+?)</script>',
        'extract_json': True,
        'transforms': [_speedrun_user, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'username', 'bio', 'image', 'location', 'pronouns', 'created_at', 'latest_activity_at', 'follower_count', 'comments_count', 'topics_count', 'speedrun_runs_count', 'links')},
    },
    'RubyGems profile': {
        'url_hints': ('rubygems.org/profiles/',),
        'flags': ['id="profile_gravatar"', 'RubyGems.org'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_rubygems_profile, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'uid', 'username', 'image', 'rubygems_gems_count', 'rubygems_downloads_count', 'website', 'twitter_username')},
    },
    'LinkedIn public profile': {
        'url_hints': ('linkedin.com/in/',),
        'flags': ['"@type":"Person"', 'linkedin.com/in/', 'media.licdn.com'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_linkedin_person, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'username', 'fullname', 'bio', 'image', 'location', 'country_code', 'occupation', 'company', 'languages', 'follower_count')},
    },
    'Issuu publisher': {
        'url_hints': ('issuu.com/',),
        # bare words, so they match the plain RSC payload and the escaped HTML alike
        'flags': ['signupYear', 'isAdSafe', 'documentCount'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_issuu_publisher, json.dumps],
        'fields': {k: (lambda k: lambda x: x.get(k))(k) for k in (
            'username', 'fullname', 'bio', 'city', 'country', 'website', 'links', 'created_at', 'follower_count', 'posts_count', 'is_organization')},
    },
    'Pixelfed profile': {
        # Pixelfed is self-hosted and versions differ: what all of them share,
        # and Mastodon profiles lack, is Laravel's csrf-token meta next to an
        # og profile titled "Name (@handle)"
        'flags': ['<meta name="csrf-token"', 'property="og:type" content="profile"', ' (@'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _pixelfed_profile,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'bio': lambda x: x.get('bio'),
            'posts_count': lambda x: x.get('posts_count'),
            'following_count': lambda x: x.get('following_count'),
            'follower_count': lambda x: x.get('follower_count'),
        },
    },
    'Escapetalk profile': {
        'url_hints': ('escapetalk.nl',),
        'flags': ['escapetalk.nl/profiel/', '<h3>Lid sinds</h3>', 'kamers gespeeld'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _escapetalk_profile,
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'created_at': lambda x: x.get('created_at'),
            'escapetalk_rooms_count': lambda x: x.get('escapetalk_rooms_count'),
            'reviews_count': lambda x: x.get('reviews_count'),
        },
    },
    'FR-Fans profile': {
        'url_hints': ('fr-fans.nl',),
        'flags': ['FR-Fans', 'Laatst online', 'Lid sinds'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _frfans_profile,
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'created_at': lambda x: x.get('created_at'),
        },
    },
    'Bierista profile': {
        'url_hints': ('bierista.nl',),
        'flags': ['bierista.nl/profiles/', 'Biercoins'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _bierista_profile,
            json.dumps,
        ],
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'location': lambda x: x.get('location'),
            'badge_count': lambda x: x.get('badge_count'),
            'bierista_coins': lambda x: x.get('bierista_coins'),
            'reviews_count': lambda x: x.get('reviews_count'),
        },
    },
    'Vinted member search': {
        'url_hints': ('vinted.',),
        'flags': ['data-testid="search-text--input"', 'self.__next_f', 'vinted'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [
            _vinted_member_search,
            json.dumps,
        ],
        'fields': {
            'uid': lambda x: x.get('uid'),
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'rating': lambda x: x.get('rating'),
            'reviews_count': lambda x: x.get('reviews_count'),
            'is_business': lambda x: x.get('is_business'),
            'url': lambda x: x.get('url'),
        },
    },
    # -- schema.org profile owners, see _ld_owner --
    '35photo': _ld_scheme('35photo.pro', ['35photo.pro/', '#profilepage']),
    'ADPList': _ld_scheme('adplist.org', ['adplist.org/mentors/', 'application/ld+json']),
    'Audiomack': _ld_scheme('audiomack.com', ['i.audiomack.com', '"MusicGroup"'],
                            location=lambda x: x['location']['name'], follower_count=None),
    'Bionluk': _ld_scheme('bionluk.com', ['bgcp.bionluk.com', 'ProfilePage'],
                          uid=lambda x: x.get('identifier'), interests=lambda x: x.get('knowsAbout')),
    'Contra': _ld_scheme('contra.com', ['https://contra.com/', 'media.contra.com', 'application/ld+json'],
                         username=lambda x: _url_tail(x['url']), location=lambda x: x.get('address')),
    'Cosmos': _ld_scheme('cosmos.so', ['https://www.cosmos.so/', 'ProfilePage']),
    'Creativepool': _ld_scheme('creativepool.com', ['img.creativepool.com', 'application/ld+json'],
                               interests=lambda x: x.get('knowsAbout')),
    'Fine Art America': _ld_scheme('fineartamerica.com', ['fineartamerica.com/profiles/', 'application/ld+json'],
                                   state=lambda x: _ld_address(x).get('addressRegion')),
    'Foriio': _ld_scheme('foriio.com', ['img.foriio.com', 'ProfilePage'],
                         username=lambda x: x.get('alternateName')),
    'Fstoppers': _ld_scheme('fstoppers.com', ['fstoppers.com/u/', '"Person"'],
                            username=lambda x: _url_tail(x['@id']),
                            state=lambda x: _ld_address(x).get('addressRegion')),
    'Know Your Meme': _ld_scheme('knowyourmeme.com', ['kym-cdn.com', 'ProfilePage'],
                                 uid=lambda x: x.get('identifier'),
                                 username=lambda x: x.get('alternateName'),
                                 posts_count=lambda x: _ld_count(x, 'WriteAction', 'agentInteractionStatistic')),
    'Leanpub': _ld_scheme('leanpub.com', ['https://leanpub.com/u/', '#person']),
    'Luma': _ld_scheme('luma.com', ['images.lumacdn.com', 'luma.com/user/', '"Person"']),
    'Magic.ly': _ld_scheme('magic.ly', ['https://magicly.bio/', 'ProfilePage'],
                           username=lambda x: x.get('alternateName')),
    'Musicboard': _ld_scheme('musicboard.app', ['https://musicboard.app/', 'ProfilePage'],
                             uid=lambda x: x.get('identifier'), fullname=None,
                             username=lambda x: _url_tail(x['url'])),
    'Rutube': _ld_scheme('rutube.ru', ['pic.rtbcdn.ru', 'ProfilePage'],
                         videos_count=lambda x: _ld_count(x, 'WriteAction', 'agentInteractionStatistic')),
    'SlideServe': _ld_scheme('slideserve.com', ['https://www.slideserve.com/', 'ProfilePage'],
                             username=lambda x: x['alternateName'].lstrip('@'),
                             location=lambda x: x['homeLocation']['name']),
    'Wellfound': _ld_scheme('wellfound.com', ['photos.wellfound.com', '"Person"'],
                            website=lambda x: x['url'] if 'wellfound.com' not in x['url'] else None,
                            state=lambda x: _ld_address(x).get('addressRegion')),
    'Werk aan de Muur': _ld_scheme('werkaandemuur.nl', ['werkaandemuur.nl', 'cdn-thumbs.ohmyprints.net', 'ProfilePage'],
                                   username=lambda x: _search_group(r'//([^./]+)\.werkaandemuur\.nl', ' '.join(x['sameAs']))),
    'Zillow': _ld_scheme('zillow.com', ['https://www.zillow.com/profile/', 'RealEstateAgent'],
                         username=lambda x: _url_tail(x['_page_url']).replace(' ', '-'),
                         phone=lambda x: x.get('telephone'), email=lambda x: x.get('email'),
                         state=lambda x: _ld_address(x).get('addressRegion')),
    'Zoomit.ir': _object_scheme('zoomit.ir', ['self.__next_f', 'https://www.zoomit.ir/author/', 'ProfilePage'], _rsc_object('userId', 'username', 'fullName'), {
        'uid': lambda x: x.get('userId'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('fullName'),
        'bio': lambda x: x.get('bio'),
        'image': lambda x: 'https://api2.zoomit.ir/media/' + x['avatar'],
    }),
    # -- public JSON APIs --
    'Audius API': _object_scheme('api.audius.co', ['"handle_lc"', '"creator_node_endpoint"'], lambda p: json.loads(p)['data'], {
        'uid': lambda x: x.get('user_id') or x.get('id'),
        'username': lambda x: x.get('handle'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('bio'),
        'location': lambda x: x.get('location'),
        'website': lambda x: x.get('website'),
        'links': lambda x: _http_links(x.get('website'), x.get('donation')),
        'image': lambda x: x['profile_picture']['1000x1000'],
        'twitter_username': lambda x: x.get('twitter_handle'),
        'instagram_username': lambda x: x.get('instagram_handle'),
        'tiktok_username': lambda x: x.get('tiktok_handle'),
        'is_verified': lambda x: x.get('is_verified'),
        'created_at': lambda x: x.get('created_at'),
        'follower_count': lambda x: x.get('follower_count'),
        'following_count': lambda x: x.get('followee_count'),
    }),
    'BeatSaver API': _object_scheme('api.beatsaver.com', ['cdn.beatsaver.com/avatar', '"totalUpvotes"'], json.loads, {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('name'),
        'bio': lambda x: x.get('description'),
        'image': lambda x: x.get('avatar'),
        'posts_count': lambda x: x['stats']['totalMaps'],
        'latest_activity_at': lambda x: x['stats']['lastUpload'],
    }),
    'Itaku API': _object_scheme('itaku.ee', ['itaku.ee/api/media', '"owner_username"'], json.loads, {
        'uid': lambda x: x.get('owner'),
        'username': lambda x: x.get('owner_username'),
        'fullname': lambda x: x.get('displayname'),
        'bio': lambda x: '\n'.join(filter(None, (x.get('lead'), x.get('description')))),
        'image': lambda x: x.get('avatar'),
        'image_bg': lambda x: x.get('cover'),
        'country': lambda x: x['country']['name'],
        'country_code': lambda x: x['country']['code'],
        'links': lambda x: _http_links(*(i.get('url') if isinstance(i, dict) else i for i in x['user_sites'])),
        'created_at': lambda x: x.get('date_added'),
        'updated_at': lambda x: x.get('date_edited'),
        'follower_count': lambda x: x.get('num_followers'),
        'following_count': lambda x: x.get('num_following'),
        'posts_count': lambda x: x.get('num_posts'),
        'photos_count': lambda x: x.get('num_gallery_images'),
    }),
    'Torre API': _object_scheme('torre.ai', ['"professionalHeadline"', '"ggId"'], lambda p: json.loads(p)['person'], {
        'uid': lambda x: x.get('ggId'),
        'username': lambda x: x.get('publicId'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('summaryOfBio'),
        'occupation': lambda x: x.get('professionalHeadline'),
        'image': lambda x: x.get('picture'),
        'location': lambda x: x['location']['name'],
        'country_code': lambda x: x['location']['countryCode'],
        'links': lambda x: _http_links(*(i.get('address') for i in x['links'])),
        'twitter_username': lambda x: _torre_link(x, 'twitter'),
        'instagram_username': lambda x: _torre_link(x, 'instagram'),
        'github_username': lambda x: _torre_link(x, 'github'),
        'is_verified': lambda x: x.get('verified'),
        'created_at': lambda x: x.get('created'),
    }),
    # -- state embedded in the page: __NEXT_DATA__, Inertia, Nuxt, RSC stream --
    'Skool': _object_scheme('skool.com', ['__NEXT_DATA__', 'assets.skool.com', '"linkInstagram"'], _next_object('pageProps', 'currentUser'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('name'),
        'fullname': lambda x: ' '.join(filter(None, (x.get('firstName'), x.get('lastName')))),
        'bio': lambda x: x['metadata'].get('bio'),
        'image': lambda x: x['metadata'].get('pictureProfile'),
        'location': lambda x: x['metadata'].get('location'),
        'website': lambda x: x['metadata'].get('linkWebsite'),
        'links': lambda x: _http_links(*(x['metadata'].get('link' + i) for i in (
            'Website', 'Facebook', 'Instagram', 'Linkedin', 'Twitter', 'Youtube'))),
        'created_at': lambda x: x.get('createdAt'),
        'updated_at': lambda x: x.get('updatedAt'),
    }),
    'daily.dev': _object_scheme('daily.dev', ['__NEXT_DATA__', 'media.daily.dev', '"socialLinks"'], _next_object('pageProps', 'user'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('bio'),
        'image': lambda x: x.get('image'),
        'image_bg': lambda x: x.get('cover'),
        'company': lambda x: ', '.join(c['name'] for c in x['companies']),
        'links': lambda x: _http_links(*(i.get('url') for i in x['socialLinks'])),
        'created_at': lambda x: x.get('createdAt'),
    }),
    'Cara': _object_scheme('cara.app', ['__NEXT_DATA__', '"publicCoffeeBadge"'], _next_object('pageProps', 'user'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('slug'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('bio'),
        'website': lambda x: x.get('website'),
        'created_at': lambda x: x.get('createdAt'),
        'follower_count': lambda x: x.get('followerCounter'),
        'following_count': lambda x: x.get('followingCounter'),
        'is_banned': lambda x: x.get('banned'),
        'is_suspended': lambda x: x.get('suspended'),
    }),
    'Glass': _object_scheme('glass.photo', ['__NEXT_DATA__', 'cdn.glass.photo', '"enable_public_profile"'], _next_object('pageProps', 'fallbackData', 'user'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('bio'),
        'website': lambda x: x.get('website'),
        'image': lambda x: x.get('profile828x0'),
    }),
    'Savee': _object_scheme('savee.com', ['__NEXT_DATA__', 'savee-cdn.com', '"followersCount"'],
                            lambda p: next((v for k, v in _next_object('initialApolloState')(p).items()
                                            if k.startswith('User:') and v.get('createdAt')), {}), {
        'uid': lambda x: x.get('_id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('name'),
        'image': lambda x: x.get('avatarURL'),
        'created_at': lambda x: x.get('createdAt'),
        'follower_count': lambda x: x.get('followersCount'),
        'following_count': lambda x: x.get('followingCount'),
        'posts_count': lambda x: x.get('itemsCount'),
    }),
    'Flowpage': _object_scheme('flow.page', ['__NEXT_DATA__', '"slugName"', '"profileImage"'], _next_object('pageProps', 'page'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('slugName'),
        'fullname': lambda x: x.get('displayName'),
        'email': lambda x: x.get('email'),
        'bio': lambda x: x.get('caption'),
        'links': lambda x: _http_links(*((i.get('actionData') or {}).get('link') for i in x['links'])),
        'is_verified': lambda x: x.get('verified'),
    }),
    'MakerWorld': _object_scheme('makerworld.com', ['__NEXT_DATA__', 'bblmw.com', '"fanCount"'], _next_object('pageProps', 'userInfo'), {
        'uid': lambda x: x.get('uid'),
        'username': lambda x: x.get('handle'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x['personal'].get('bio'),
        'image': lambda x: x.get('avatar'),
        'image_bg': lambda x: x['personal'].get('backgroundUrl'),
        'links': lambda x: _http_links(*x['personal']['links']),
        'follower_count': lambda x: x.get('fanCount'),
        'following_count': lambda x: x.get('followCount'),
        'likes_count': lambda x: x.get('likeCount'),
        'posts_count': lambda x: x['MWCount']['designCount'],
    }),
    'Werkspot': _object_scheme('werkspot.nl', ['__NEXT_DATA__', '"ServicePro"', '"companyNumber"'],
                               lambda p: next((v for k, v in _next_object('apolloState')(p).items()
                                               if k.startswith('ServicePro:')), {}), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('slug'),
        'company': lambda x: x['companyProfile'].get('companyName'),
        'bio': lambda x: x['companyProfile'].get('companyBio'),
        'werkspot_kvk_number': lambda x: x.get('companyNumber'),
    }),
    'Hardcover': _object_scheme('hardcover.app', ['data-page=', 'assets.hardcover.app', 'followedUsersCount'], _inertia_object('user'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('bio'),
        'image': lambda x: x['image']['url'],
        'location': lambda x: x.get('location'),
        'links': lambda x: _http_links(*(i.get('url') for i in x['links'])),
        'created_at': lambda x: x.get('createdAt'),
        'follower_count': lambda x: x.get('followersCount'),
        'following_count': lambda x: x.get('followedUsersCount'),
    }),
    'SavvyCal': _object_scheme('savvycal.com', ['data-page=', 'savvycal.com', '"websites"'], _inertia_object(), {
        'uid': lambda x: x['scope'].get('id'),
        'username': lambda x: x['scope'].get('slug'),
        'fullname': lambda x: x['scope'].get('name'),
        'bio': lambda x: x['profile'].get('description'),
        'location': lambda x: x['profile'].get('location'),
        'image': lambda x: x['scope'].get('avatarUrl'),
        'links': lambda x: _http_links(*(i.get('url') for i in x['profile']['websites'])),
        'is_verified': lambda x: x['profile'].get('verified'),
    }),
    'StackBlitz': _object_scheme('stackblitz.com', ['data-page=', 'profileProps', 'stackblitz.com/avatars'], _inertia_object('profileProps', 'user'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('name'),
        'image': lambda x: x.get('avatar'),
        'created_at': lambda x: x.get('createdAt'),
    }),
    'Campsite': _object_scheme('campsite.bio', ['__NUXT_DATA__', 'cdn.campsite.bio', 'socialAccounts'], _nuxt_object('campsite', 'socialAccounts'), {
        'uid': lambda x: x['campsite']['_id']['$oid'],
        'username': lambda x: x['campsite'].get('username') or x['campsite'].get('slug'),
        'fullname': lambda x: x['user'].get('first_name'),
        'links': lambda x: _http_links(*(i.get('url') for i in x['links'] + x['socialAccounts'])),
        'email': lambda x: next((i['url'] for i in x['socialAccounts'] if i.get('type') == 'email'), None),
        'created_at': lambda x: x['campsite'].get('created_at'),
    }),
    '8a.nu': _object_scheme('8a.nu', ['__NUXT_DATA__', 'eightAId', 'userSlug'], _nuxt_object('eightAId', 'userSlug', 'totalFollowers'), {
        'uid': lambda x: x.get('eightAId'),
        'username': lambda x: x.get('userSlug'),
        'fullname': lambda x: ' '.join(filter(None, (x.get('firstName'), x.get('lastName')))),
        'image': lambda x: x.get('avatar'),
        'city': lambda x: x.get('city'),
        'country': lambda x: x.get('countryName'),
        'country_code': lambda x: x.get('country'),
        'follower_count': lambda x: x.get('totalFollowers'),
        'following_count': lambda x: x.get('totalFollowings'),
        'is_private': lambda x: x.get('isPrivate'),
    }),
    'Petje af': _object_scheme('petjeaf.com', ['__NUXT_DATA__', 'api.petje.app', 'thanks-page'], _nuxt_object('slug', 'interval', 'thanks-page'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('slug'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('description'),
        'created_at': lambda x: x.get('createdAt'),
        'updated_at': lambda x: x.get('updatedAt'),
    }),
    'Medal': _object_scheme('medal.tv', ['self.__next_f', 'cdn.medal.tv', 'publicSessions'], _rsc_object('userId', 'userName', 'submissions'), {
        'uid': lambda x: x.get('userId'),
        'username': lambda x: x.get('userName'),
        'fullname': lambda x: x.get('displayName'),
        'bio': lambda x: x.get('slogan'),
        'image': lambda x: x.get('thumbnail'),
        'created_at': lambda x: _ms_date(x['createdAt']),
        'latest_activity_at': lambda x: _ms_date(x['state']['timestamp']),
        'follower_count': lambda x: x.get('followers'),
        'following_count': lambda x: x.get('following'),
        'videos_count': lambda x: x.get('submissions'),
    }),
    'Stan Store': _object_scheme('stan.store', ['self.__next_f', 'assets.stanwith.me', 'socials_meta'], _rsc_object('username', 'full_name', 'data'), {
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('full_name'),
        'image': lambda x: x.get('user_image'),
        'bio': lambda x: x['data'].get('bio'),
        'twitter_username': lambda x: x['data']['socials'].get('twitter'),
        'instagram_username': lambda x: x['data']['socials'].get('instagram'),
        'tiktok_username': lambda x: x['data']['socials'].get('tiktok'),
        'social_links': lambda x: {k: v for k, v in x['data']['socials'].items() if v},
    }),
    'Nexus Mods': _object_scheme('nexusmods.com', ['self.__next_f', 'avatars.nexusmods.com', 'endorsementsGiven'], _rsc_object('memberId', 'joined', 'kudos'), {
        'uid': lambda x: x.get('memberId'),
        'username': lambda x: x.get('name'),
        'bio': lambda x: x.get('about'),
        'image': lambda x: x.get('avatar'),
        'country_code': lambda x: x.get('country'),
        'role': lambda x: ', '.join(x['roles']),
        'created_at': lambda x: x.get('joined'),
        'latest_activity_at': lambda x: x.get('lastActive'),
        'posts_count': lambda x: x.get('posts'),
        'views_count': lambda x: x.get('views'),
    }),
    'lit.link': _object_scheme('lit.link', ['self.__next_f', 'storage.lit.link', 'profileLinks'], _rsc_object('creatorId', 'urlPath', 'profileLinks'), {
        'uid': lambda x: x.get('userId'),
        'username': lambda x: x.get('urlPath'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: '\n'.join(filter(None, (x.get('catchphrase'), x.get('profileText')))),
        'image': lambda x: x.get('pictureUrl'),
        'links': lambda x: _http_links(*(i.get('url') for i in x['snsIconLinks']), *(
            part.get('url') for i in x['profileLinks'] for part in i.values() if isinstance(part, dict))),
    }),
    'Donatik': _object_scheme('donatik.ua', ['self.__next_f', 'donatik', 'sendPaymentButtonLabel'], _rsc_object('username', 'pageUrl', 'verificationLevel'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('firstName'),
        'image': lambda x: x['avatar'].get('src'),
        'links': lambda x: _http_links(*(x.get(i) for i in (
            'instagram', 'youtube', 'twitch', 'kick', 'telegram', 'tiktok', 'twitter', 'facebook', 'discord'))),
    }),
    'Udio': _object_scheme('udio.com', ['self.__next_f', 'udio', 'tiktok_username'], _rsc_object('username', 'full_name', 'ig_username'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('full_name'),
        'bio': lambda x: x.get('description'),
        'website': lambda x: x.get('website'),
        'image': lambda x: x.get('avatar_url'),
        'twitter_username': lambda x: x.get('x_username'),
        'instagram_username': lambda x: x.get('ig_username'),
        'tiktok_username': lambda x: x.get('tiktok_username'),
        'updated_at': lambda x: x.get('updated_at'),
        'follower_count': lambda x: x.get('follower_count'),
        'following_count': lambda x: x.get('following_count'),
        'is_private': lambda x: x.get('private'),
    }),
    'Whatnot': _object_scheme('whatnot.com', ['self.__next_f', 'PublicUserNode', 'images.whatnot.com'], _rsc_object('username', 'followerCount', 'soldCount'), {
        'uid': lambda x: b64decode(x['id']).decode().partition(':')[2],
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('displayName'),
        'bio': lambda x: x.get('bio'),
        'image': lambda x: x['profileImage'].get('url'),
        'follower_count': lambda x: x.get('followerCount'),
        'following_count': lambda x: x.get('followingCount'),
    }),
    'Frontend Mentor': _object_scheme('frontendmentor.io', ['self.__next_f', 'frontendmentor.io', 'mentorScore'], _rsc_object('username', 'mentorScore', 'links'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('displayName'),
        'bio': lambda x: x.get('bio'),
        'image': lambda x: x.get('avatar'),
        'location': lambda x: x.get('location'),
        'links': lambda x: _http_links(*x['links'].values()),
        'github_username': lambda x: _url_tail(x['links']['gitHub']),
        'posts_count': lambda x: x.get('solutionCount'),
        'comments_count': lambda x: x.get('commentCount'),
    }),
    'Inkitt': _object_scheme('inkitt.com', ['self.__next_f', 'inkitt.com', 'large_profile_picture_url'], _rsc_object('username', 'followers_count', 'wall_post_settings'), {
        'uid': lambda x: x.get('id'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x.get('name'),
        'bio': lambda x: x.get('description'),
        'image': lambda x: x.get('large_profile_picture_url'),
        'follower_count': lambda x: x.get('followers_count'),
        'following_count': lambda x: x.get('followings_count'),
    }),
    'WEBTOON': _object_scheme('webtoons.com', ['self.__next_f', 'wcommunity', 'creatorId'], _rsc_object('creatorId', 'cuid', 'nickname'), {
        'uid': lambda x: x.get('creatorId'),
        'username': lambda x: x.get('profileUrl'),
        'fullname': lambda x: x.get('nickname'),
        'bio': lambda x: x.get('bio'),
        'image': lambda x: x.get('profileImageUrl'),
        'locale': lambda x: x.get('language'),
        'follower_count': lambda x: x.get('followerCount'),
    }),
    'OnlyLinks': _object_scheme('onlylinks.com', ['self.__next_f', 'onlylinks.com', 'socialLinks'], _rsc_object('profile', 'socials', 'blocks'), {
        'uid': lambda x: x['profile'].get('id'),
        'username': lambda x: x['profile'].get('username'),
        'fullname': lambda x: x['profile'].get('displayName'),
        'bio': lambda x: x['profile'].get('bio'),
        'links': lambda x: _http_links(*(i.get('url') for i in x['socials']['socialLinks'])),
        'created_at': lambda x: x['profile'].get('createdAt'),
        'updated_at': lambda x: x['profile'].get('updatedAt'),
    }),
    'guns.lol': _object_scheme('guns.lol', ['self.__next_f', 'guns.lol', 'account_created'], _rsc_object('uid', 'account_created', 'config'), {
        'uid': lambda x: x.get('uid'),
        'username': lambda x: x.get('username'),
        'fullname': lambda x: x['config'].get('display_name'),
        'bio': lambda x: x['config'].get('description'),
        'image': lambda x: x['config'].get('avatar'),
        'location': lambda x: x['config'].get('location'),
        'email': lambda x: _guns_lol_socials(x).get('email'),
        'twitter_username': lambda x: _guns_lol_handle(x, 'twitter'),
        'instagram_username': lambda x: _guns_lol_handle(x, 'instagram'),
        'github_username': lambda x: _guns_lol_handle(x, 'github'),
        'telegram_username': lambda x: _guns_lol_handle(x, 'telegram'),
        'social_links': _guns_lol_socials,
        'links': lambda x: _http_links(*_guns_lol_socials(x).values()),
        'created_at': lambda x: parse_datetime(x['account_created']),
        'views_count': lambda x: x['config'].get('page_views'),
    }),
    'haunt.gg': _object_scheme('haunt.gg', ['self.__next_f', 'haunt.gg', 'aliasCount'], _rsc_object('id', 'uid', 'aliasCount'), {
        'uid': lambda x: x.get('uid'),
        'username': lambda x: x.get('name'),
    }),
    # -- plain HTML --
    'Bio Link': {
        'url_hints': ('bio.link',),
        'flags': ['https://bio.link/', 'cdn.bio.link'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(_meta(x, 'og:url')),
            'fullname': lambda x: _meta(x, 'og:title'),
            'bio': lambda x: _meta(x, 'og:description') or None,
            'image': lambda x: _meta(x, 'og:image'),
            'links': lambda x: _bs_links(x, 'a.social-icon-anchor, a.page-item-each'),
        },
    },
    'F2F': {
        'url_hints': ('f2f.com',),
        'flags': [' | F2F.com</title>', 'rel="canonical" href="https://f2f.com/'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(x.select_one('link[rel=canonical]')['href']),
            'fullname': lambda x: x.title.get_text().rpartition(' (@')[0].strip(),
            'bio': lambda x: _meta(x, 'description', tag_attr='name') or None,
        },
    },
    'SoFurry': {
        'url_hints': ('sofurry.com',),
        'flags': [' - SoFurry</title>', '"@type":"ProfilePage"'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(x.select_one('link[rel=canonical]')['href']),
            'fullname': lambda x: _bs_text(x, 'h1'),
            'bio': lambda x: _meta(x, 'og:description') or None,
            'image': lambda x: x.select_one('img[src*="/users/avatars/"]')['src'],
            'links': lambda x: _bs_links(x, 'a.group[target=_blank]:not([href*="//sofurry.com"])'),
        },
    },
    'Choko.Link': {
        'url_hints': ('choko.link',),
        'flags': ['content.choko.link', 'Choko.Link'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(_meta(x, 'og:url', tag_attr='name')),
            'fullname': lambda x: _bs_text(x, 'h1'),
            'bio': lambda x: _meta(x, 'description', tag_attr='name') or None,
            'links': lambda x: _bs_links(x, 'a.ch00kko0'),
        },
    },
    'The StoryGraph': {
        'url_hints': ('app.thestorygraph.com',),
        'flags': ['| The StoryGraph</title>', '/profile/'],
        'bs': True,
        'fields': {
            'username': lambda x: x.title.get_text().rpartition(' | ')[0].strip(),
            'links': lambda x: _bs_links(x, 'a[title^="Visit "]'),
        },
    },
    'Lospec': {
        'url_hints': ('lospec.com',),
        'flags': ['cdn.lospec.com', 'class="profile-header"'],
        'bs': True,
        'fields': {
            'uid': lambda x: x.select_one('.follow-button')['data-user'],
            'username': lambda x: _bs_text(x, '.name-line h2').lstrip('@'),
            'fullname': lambda x: _bs_text(x, '.name-line h1'),
            'bio': lambda x: _bs_text(x, '.last-seen + p:not(.links)'),
            'image': lambda x: x.select_one('.profile-header img.avatar')['src'],
            'links': lambda x: _bs_links(x, 'a.outbound-link'),
            'follower_count': lambda x: _bs_text(x, '.follower-count'),
        },
    },
    'Payhip': {
        'url_hints': ('payhip.com',),
        'flags': ['https://payhip.com/', 'ap-top-author-details'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(_meta(x, 'og:url')),
            'fullname': lambda x: _bs_text(x, '.ap-top-author-details h1'),
            'links': lambda x: _bs_links(x, '.on-the-web-wrapper a'),
        },
    },
    'Changelog': {
        'url_hints': ('changelog.com',),
        'flags': ['cdn.changelog.com', 'topic-header-avatar', '/request/new'],
        'bs': True,
        'fields': {
            'fullname': lambda x: _bs_text(x, 'h2.topic-header-title'),
            'bio': lambda x: _bs_text(x, '.topic-header-description'),
            'image': lambda x: x.select_one('.topic-header-avatar img')['src'],
            'location': lambda x: x.select_one('.topic-header-meta').find(string=True).strip(' \n·') or None,
            'links': lambda x: _bs_links(x, '.topic-header-meta a[rel~=external]'),
        },
    },
    'Replicate': {
        'url_hints': ('replicate.com',),
        'flags': ['https://replicate.com/', '<span class="sr-only">GitHub</span>'],
        'bs': True,
        'fields': {
            'username': lambda x: x.title.get_text().partition('|')[0].strip(),
            'links': lambda x: _bs_links(x, 'dl dd a'),
        },
    },
    'DoraHacks': {
        'url_hints': ('dorahacks.io',),
        'flags': ['https://dorahacks.io/builder/', '| Builder | DoraHacks'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(_meta(x, 'og:url')),
            'fullname': lambda x: _meta(x, 'og:title').partition(' | ')[0],
            'bio': lambda x: _meta(x, 'og:description') or None,
        },
    },
    'Indie Hackers': {
        'url_hints': ('indiehackers.com',),
        'flags': ['Indie Hackers', 'socials-block__list-item'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(_meta(x, 'og:url')),
            'fullname': lambda x: _meta(x, 'og:title').partition(' (@')[0],
            'bio': lambda x: _meta(x, 'og:description'),
            'links': lambda x: _bs_links(x, 'a.socials-block__list-item'),
        },
    },
    'hearthis.at': {
        'url_hints': ('hearthis.at',),
        # the 404 page repeats the requested name in og:url; only a profile is a MusicGroup
        'flags': ['img.hearthis.at', 'content="hearthis.at"', 'itemtype="https://schema.org/MusicGroup"'],
        'bs': True,
        'fields': {
            'username': lambda x: _url_tail(_meta(x, 'og:url')),
            'fullname': lambda x: _meta(x, 'og:title'),
            'bio': lambda x: _meta(x, 'og:description') or None,
            'image': lambda x: _meta(x, 'og:image'),
            'links': lambda x: [u for u in _http_links(*(
                parse_qs(urlparse(a['href']).query).get('url', [None])[0] for a in x.select('a[href*="/l.php?url="]')
            )) if not u.startswith('https://hearthis.at')] or None,
        },
    },
    'PeerTube API': {
        # GET /api/v1/accounts/<name>
        'flags': ['"hostRedundancyAllowed"', '"followersCount"', '"displayName"'],
        'regex': r'^\s*(\{[\s\S]+\})\s*$',
        'extract_json': True,
        'fields': {
            'uid': lambda x: x.get('id'),
            'username': lambda x: x.get('name'),
            'fullname': lambda x: x.get('displayName') or None,
            'bio': lambda x: x.get('description') or None,
            'image': _peertube_avatar,
            'follower_count': lambda x: x.get('followersCount'),
            'following_count': lambda x: x.get('followingCount'),
            'created_at': lambda x: x.get('createdAt'),
            'updated_at': lambda x: x.get('updatedAt'),
        },
    },
    'DataLife Engine': {
        # dle_root and dle_login_hash are set by the engine's own inline script on
        # every page; whether the page is a profile is decided in the transform
        'flags': ['dle_root', 'dle_login_hash'],
        'regex': r'^([\s\S]+)$',
        'extract_json': True,
        'transforms': [_dle_profile],
        'transform_needs_url': True,
        'fields': {
            'username': lambda x: x.get('username'),
            'fullname': lambda x: x.get('fullname'),
            'image': lambda x: x.get('image'),
            'role': lambda x: x.get('role'),
            'location': lambda x: x.get('location'),
            'created_at': lambda x: x.get('created_at'),
            'latest_activity_at': lambda x: x.get('latest_activity_at'),
            'posts_count': lambda x: x.get('posts_count'),
            'comments_count': lambda x: x.get('comments_count'),
        },
    },
}

# -- Plugin loading (must come after the built-in schemes dict is defined) --
from .plugins import load_plugins  # noqa: E402
load_plugins(schemes)
