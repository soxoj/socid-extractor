# Changelog

## [Unreleased]

* New schemes for Dutch sites: Partyflock, YouNow (broadcast info API), Newsifier (AjaxShowtime, F1Maximaal, InDeLeiderstrui, Dartsnieuws) and the Pepper deal sites (Pepper NL, mydealz, hotukdeals, dealabs, Chollometro, Promodescuentos, Pepper PL, Preisjaeger, Pepperdeals).
* Gitea 1.21 and older: a second scheme for instances whose profile page predates the avatar card the `Gitea / Forgejo` scheme looks for (username, fullname, image, registration, location, website, follower and following counts). 61 of the 558 Gitea instances that answered from maigret's database run such a version.
* Add extraction for the Misskey `users/show` API and the forks that answer like it (uid, username, fullname, bio, image, banner, location, birthday, links, registration, last update, follower, following and note counts). 369 of the 394 instances in maigret's database answered with a profile.
* Add extraction for the PeerTube accounts API (uid, username, fullname, bio, image, registration, last update, follower and following counts). 376 of the 401 PeerTube instances asked from maigret's database answered with an account.
* Add extraction for DataLife Engine sites (username, fullname, image, group, location, registration, last visit, publication and comment counts). Read by the labels of the stock profile template in Russian, Ukrainian and English, since every site has its own markup: 541 of the 781 DLE sites that answered from maigret's database give a profile.
* The AI fallback uses `gpt-6-luna` instead of `gpt-4o`, which OpenAI shuts down on 14 January 2027.
* XenForo: the username no longer carries the member title ("New member") or a badge such as a verified tick on themes that put them next to or inside the name.
* More schemes for Dutch sites: Pixelfed profiles (fotofed.nl, echobeach.nl and any other instance), Escapetalk, FR-Fans and Bierista.
* phpBB profile pages give the member id and join date on boards that hide search from guests, read from the page's canonical link.
* New scheme for Vinted's member search (all country sites): member id, login, business name, avatar, rating, review count and profile link, for the result whose login is the searched name.
* `--file` always reads the page as UTF-8, so it no longer crashes or garbles text on Windows.
* `--file` uses the address given with `--url`, so schemes that need it (Flarum API, Invision findMember API, MyBB get_users API, DataLife Engine) work on saved pages. The page is not downloaded.
* Allow `python-dateutil` 4.x.
* Paragraph: read profiles again, the API stopped sending two of the keys we looked for.
* Add extraction for 21 sites in maigret's top 500 that returned nothing: Discogs (the profile page, not only the API), Bandcamp fans, OpenStreetMap, Pexels, Kickstarter, DigitalOcean Community, Figma, DEV Community, Strava, note, Ultimate Guitar, Laracasts, Genius, Speaker Deck, HackerOne, crates.io, MusicBrainz, Speedrun.com, RubyGems, LinkedIn public profiles and Issuu
* Fix `--cookie-jar` dropping cookies when a domain has cookies for more than one path.

## [0.1.2] - 2026-11-20
**Highlights:**

* Substack profiles now also give subscriber counts -- a rounded number, Substack's own bucket word for it, and the bestseller tier
* Fix Habr extraction, which had gone silently empty, and add registration, last activity, post and comment counts
* Drop two dead Habr schemes, `Habr` and `Habrahabr HTML (old)`, which looked for markup the site no longer sends
* Add extraction for Flarum forums (uid, username, fullname, image, registration) by @CallahanB-cpu in https://github.com/soxoj/socid-extractor/pull/310
* Add extraction for BuddyPress member pages (uid, username, fullname, image, last activity)
* Add extraction for Vanilla forums (username, image, registration, last activity, visits, points, role)
* Refresh the request User-Agent -- the five-year-old Chrome 94 string had started getting 403s
* Add extraction for Gitea and Forgejo instances (username, fullname, image, registration, follower and following counts)
* GitLab extraction now works on any instance, not only gitlab.com -- 286 of them are in maigret's database
* Mastodon extraction now works on any instance, instead of the list of hosts it used to carry
* Add extraction for bbPress forums (username, fullname, image, registration, forum role, topic and reply counts)
* Add extraction for the bunq.me fundraiser-profile API (uid, username, fullname, image, country_code, iban, bunq_invite_username, account_type)

**All changes:**

* Extend Instagram GraphQL scheme with bio links, tagged usernames, post count by @tgalery in https://github.com/soxoj/socid-extractor/pull/262
* Add 6 profile schemes; extend Substack and YouTube extraction by @soxoj in https://github.com/soxoj/socid-extractor/pull/263
* Add osu! scheme. by @TecnoCreeper in https://github.com/soxoj/socid-extractor/pull/264
* Added Fansly, fixed 500px, BlueSky, Pinterest by @soxoj in https://github.com/soxoj/socid-extractor/pull/265
* Add QQ Qzone/Bilibili schemes and fix revision.py crash by @soxoj in https://github.com/soxoj/socid-extractor/pull/266
* Threads: extract more data by @TecnoCreeper in https://github.com/soxoj/socid-extractor/pull/267
* Add Lens Protocol (Hey/Orb/Buttrfly) scheme by @soxoj in https://github.com/soxoj/socid-extractor/pull/269
* Added AI fallback extractor by @soxoj in https://github.com/soxoj/socid-extractor/pull/270
* Added ReadTheDocs documentation in English and Chinese by @soxoj in https://github.com/soxoj/socid-extractor/pull/272
* Gravatar postprocessor issue fix by @soxoj in https://github.com/soxoj/socid-extractor/pull/274
* SoundCloud: updated scheme and fixed test by @TecnoCreeper in https://github.com/soxoj/socid-extractor/pull/271
* feat: add HuggingFace API extraction scheme to support profile parsing by @kaifcodec in https://github.com/soxoj/socid-extractor/pull/275
* Update openai requirement from <3.0,>=1.0 to >=1.0,<4.0 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/277
* feat: update HackerNews extraction to avoid API timeout and use HTML parsing by @kaifcodec in https://github.com/soxoj/socid-extractor/pull/276
* Added Teletype.in by @ayxkaddd in https://github.com/soxoj/socid-extractor/pull/281
* Merge the extended plugin pack into the built-in schemes by @soxoj in https://github.com/soxoj/socid-extractor/pull/280
* Discourse: one scheme for every instance, not a list of hosts by @soxoj in https://github.com/soxoj/socid-extractor/pull/283
* Update the counts in README and the docs by @soxoj in https://github.com/soxoj/socid-extractor/pull/284
* Patreon: rewrite scheme for Next.js, add App Router variant by @soxoj in https://github.com/soxoj/socid-extractor/pull/286
* Don't let one scheme's transform error kill the whole extraction by @soxoj in https://github.com/soxoj/socid-extractor/pull/285
* Install as socid-extractor too, not just socid_extractor by @soxoj in https://github.com/soxoj/socid-extractor/pull/287
* XenForo: one scheme for all 319 forums in maigret's database by @soxoj in https://github.com/soxoj/socid-extractor/pull/288
* Skip the 500px test while their API is migrating by @soxoj in https://github.com/soxoj/socid-extractor/pull/297
* Un-skip 500px, repoint Snapchat, skip the broken Fragment test by @soxoj in https://github.com/soxoj/socid-extractor/pull/300
* Skip four e2e tests that master is red on by @soxoj in https://github.com/soxoj/socid-extractor/pull/306
* Mention ShareTrace in the README and the docs index by @soxoj in https://github.com/soxoj/socid-extractor/pull/305
* feat: extract vBulletin profile identifiers by @tomatotomata in https://github.com/soxoj/socid-extractor/pull/296
* feat: extract Lemmy v3 profile metadata by @GreedyC in https://github.com/soxoj/socid-extractor/pull/299
* Treat a scheme's ValueError as a miss, not a crash by @soxoj in https://github.com/soxoj/socid-extractor/pull/301
* Add NodeBB profile extraction by @packetcanvas in https://github.com/soxoj/socid-extractor/pull/298
* Gravatar: resolve the username through url_mutations, not in the postprocessor by @paoValle in https://github.com/soxoj/socid-extractor/pull/304
* phpBB: one scheme for the 151 forums in maigret's database by @VamikaSinghal in https://github.com/soxoj/socid-extractor/pull/303
* osu!: assert the instant, not how osu! spells it by @soxoj in https://github.com/soxoj/socid-extractor/pull/308
* MediaWiki: cover every wiki, not just Wikipedia by @soxoj in https://github.com/soxoj/socid-extractor/pull/289
* Update python-dateutil requirement from <3.0,>=2.8.1 to >=2.8.1,<4.0 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/307
* Raise the default read timeout from 3 to 10 seconds by @soxoj in https://github.com/soxoj/socid-extractor/pull/309
* Snapchat: rewrite for schema.org, fix Paragraph fullname and the NodeBB fixture by @soxoj in https://github.com/soxoj/socid-extractor/pull/313
* GitLab and Mastodon: one scheme per engine instead of a list of hosts by @soxoj in https://github.com/soxoj/socid-extractor/pull/314
* Gitea / Forgejo: one scheme for the 417 instances in maigret's database by @delilzagros in https://github.com/soxoj/socid-extractor/pull/312
* Add bunq.me fundraiser-profile API scheme by @7677865466 in https://github.com/soxoj/socid-extractor/pull/311
* bbPress: one scheme for the 64 boards in maigret's database by @soxoj in https://github.com/soxoj/socid-extractor/pull/315
* BuddyPress and Vanilla: one scheme each for the boards maigret knows by @soxoj in https://github.com/soxoj/socid-extractor/pull/316
* Added Flarum Scheme by @CallahanB-cpu in https://github.com/soxoj/socid-extractor/pull/310
* Habr: read the Pinia store, and drop the two dead schemes by @soxoj in https://github.com/soxoj/socid-extractor/pull/317
* Field names: follow FIELDS.md, and check new ones in the suite by @soxoj in https://github.com/soxoj/socid-extractor/pull/318
* NodeBB: the test board went down, move to one that is up by @soxoj in https://github.com/soxoj/socid-extractor/pull/320
* Substack: read the subscriber counts the profile API already gives by @soxoj in https://github.com/soxoj/socid-extractor/pull/319
* Point the 500px scheme at the API that is still up by @soxoj in https://github.com/soxoj/socid-extractor/pull/321
* Four small fixes: ok.ru timeout, docs version, method count, TLS check by @soxoj in https://github.com/soxoj/socid-extractor/pull/322


**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.1.1...v0.1.2

## [0.1.1] - 2026-07-13
* Add extraction for BuyMeACoffee and fix Weibo test docstring by @kaifcodec in https://github.com/soxoj/socid-extractor/pull/251
* fix: LeetCode GraphQL extraction with newer api endpoint query by @kaifcodec in https://github.com/soxoj/socid-extractor/pull/252
* add: instagram graphql extractor by @kaifcodec in https://github.com/soxoj/socid-extractor/pull/253
* feat: add 5 ORCID-keyed academic schemes (ORCID, OpenAlex, arXiv, DBLP, Semantic Scholar) by @soxoj in https://github.com/soxoj/socid-extractor/pull/254
* DeviantArt fixes by @soxoj in https://github.com/soxoj/socid-extractor/pull/256
* Added snapchat.com by @ayxkaddd in https://github.com/soxoj/socid-extractor/pull/257
* Added bio.site by @ayxkaddd in https://github.com/soxoj/socid-extractor/pull/258
* Added Faceit by @ayxkaddd in https://github.com/soxoj/socid-extractor/pull/259

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.1.0...v0.1.1

## [0.1.0] - 2026-05-26
* Change release trigger from 'created' to 'published' by @soxoj in https://github.com/soxoj/socid-extractor/pull/233
* Bump pytest from 9.0.2 to 9.0.3 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/230
* Substack and Calendly fixes; Discourse support added by @soxoj in https://github.com/soxoj/socid-extractor/pull/235
* Add Virgool profile scheme (Persian blog platform, Next.js RSC SSR) by @CasperCodes-CPU in https://github.com/soxoj/socid-extractor/pull/236
* Fixes for false positive matchers and ontology by @soxoj in https://github.com/soxoj/socid-extractor/pull/237
* Added extractor name as service info in response by @soxoj in https://github.com/soxoj/socid-extractor/pull/239
* Tests fixes, fix some fields according to ontology, dates normalization by @soxoj in https://github.com/soxoj/socid-extractor/pull/240
* Update README and CONTRIBUTING by @soxoj in https://github.com/soxoj/socid-extractor/pull/241
* Add Python versions 3.13 and 3.14 to workflow by @soxoj in https://github.com/soxoj/socid-extractor/pull/242
* Bump pytest-rerunfailures from 16.1 to 16.2 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/244
* Capture username in Medium RSS schema by @razbenya in https://github.com/soxoj/socid-extractor/pull/243
* Update README with field ontology link by @soxoj in https://github.com/soxoj/socid-extractor/pull/245
* Update of Readme, improvements for GitHub/Gitlab, JSON output by @soxoj in https://github.com/soxoj/socid-extractor/pull/246
* Bump pytest-rerunfailures from 16.2 to 16.3 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/247
* chore: pyproject cleanup by @soxoj in https://github.com/soxoj/socid-extractor/pull/248

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.0.28...v0.1.0

## [0.0.28] - 2026-04-09
* A few improvements, tests fixed by @soxoj in https://github.com/soxoj/socid-extractor/pull/204
* Additional tests by @soxoj in https://github.com/soxoj/socid-extractor/pull/205
* added duolingo.com by @ayxkaddd in https://github.com/soxoj/socid-extractor/pull/199
* feat(schemes): TwitchTracker, Chess.com API, Roblox user/lookup, MAL,… by @soxoj in https://github.com/soxoj/socid-extractor/pull/206
* Bump pytest from 8.3.4 to 9.0.2 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/203
* Bump pytest-xdist from 3.6.1 to 3.8.0 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/192
* Update beautifulsoup4 requirement from ~=4.12.3 to ~=4.14.3 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/202
* Bump pytest-rerunfailures from 15.0 to 16.1 by @dependabot[bot] in https://github.com/soxoj/socid-extractor/pull/198
* feat(cli): optional URL hint pre-check by @soxoj in https://github.com/soxoj/socid-extractor/pull/207
* Add Pinterest link extraction and URL mutation support by @Copilot in https://github.com/soxoj/socid-extractor/pull/208
* Add 6 new extractors: Fandom, Substack, Hashnode, Rarible, CSSBattle,… by @soxoj in https://github.com/soxoj/socid-extractor/pull/211
* Add Periscope (pscp.tv) extraction test and broadcasts_count field by @Copilot in https://github.com/soxoj/socid-extractor/pull/212
* Fix BuzzFeed extraction: update stale page flag by @Copilot in https://github.com/soxoj/socid-extractor/pull/210
* Add YouTube, Wikipedia, Lesswrong, Bluesky, Scratch, DailyMotion, Sli… by @soxoj in https://github.com/soxoj/socid-extractor/pull/213
* Add Habr, Taplink, Product Hunt, Threads extractors; improve XVideos,… by @soxoj in https://github.com/soxoj/socid-extractor/pull/215
* Add Chess.com and Roblox by @soxoj in https://github.com/soxoj/socid-extractor/pull/216
* Fix broken Facebook profile parsing by @Copilot in https://github.com/soxoj/socid-extractor/pull/217
* Add Stack Exchange API, LeetCode GraphQL, Boosty API by @soxoj in https://github.com/soxoj/socid-extractor/pull/220
* Pyproject toml migration by @soxoj in https://github.com/soxoj/socid-extractor/pull/221
* Add Smule profile extraction by @Copilot in https://github.com/soxoj/socid-extractor/pull/219
* License change to MIT by @soxoj in https://github.com/soxoj/socid-extractor/pull/222
* Fix Threads and Chess parsing by @soxoj in https://github.com/soxoj/socid-extractor/pull/224
* Crypto/Web3 platform extractors with crosslinks by @soxoj in https://github.com/soxoj/socid-extractor/pull/225
* Fix Threads parsing by @soxoj in https://github.com/soxoj/socid-extractor/pull/226
* Add Weibo API scheme for JSON profile extraction by @Copilot in https://github.com/soxoj/socid-extractor/pull/214
* Add plugins support by @soxoj in https://github.com/soxoj/socid-extractor/pull/227
* Fix descr extraction for Boosty by @soxoj in https://github.com/soxoj/socid-extractor/pull/228
* Fix Vimeo extraction by @soxoj in https://github.com/soxoj/socid-extractor/pull/229
* Bump to 0.0.28 by @soxoj in https://github.com/soxoj/socid-extractor/pull/231

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.0.27...v0.0.28

## [0.0.27] - 2024-12-12
* Fixed extraction of Gravatar username by @soxoj in https://github.com/soxoj/socid-extractor/pull/178
* Added SOWEL techniques by @soxoj in https://github.com/soxoj/socid-extractor/pull/176
* Bump pytest from 7.3.0 to 7.4.2 by @dependabot in https://github.com/soxoj/socid-extractor/pull/167
* Update beautifulsoup4 requirement from ~=4.12.2 to ~=4.12.3 by @dependabot in https://github.com/soxoj/socid-extractor/pull/175
* Bump pytest-xdist from 3.3.1 to 3.5.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/172
* Bump pytest from 7.4.2 to 7.4.4 by @dependabot in https://github.com/soxoj/socid-extractor/pull/174
* Bump pytest-rerunfailures from 12.0 to 13.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/173
* Bump pytest from 7.4.4 to 8.3.4 by @dependabot in https://github.com/soxoj/socid-extractor/pull/182
* Bump pytest-xdist from 3.5.0 to 3.6.1 by @dependabot in https://github.com/soxoj/socid-extractor/pull/181
* Bump pytest-rerunfailures from 13.0 to 15.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/180

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.0.26...v0.0.27

## [0.0.26] - 2023-10-11
* Update python-package.yml by @soxoj in https://github.com/soxoj/socid-extractor/pull/160
* Update README.md by @soxoj in https://github.com/soxoj/socid-extractor/pull/161
* Repairing most of the tests, updating schemes.py accordingly by @MeowyPouncer in https://github.com/soxoj/socid-extractor/pull/162
* Bump pytest-xdist from 2.5.0 to 3.3.1 by @dependabot in https://github.com/soxoj/socid-extractor/pull/164
* Bump pytest-rerunfailures from 10.2 to 12.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/163
* Bump pytest from 7.1.2 to 7.3.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/151
* Update beautifulsoup4 requirement from ~=4.11.1 to ~=4.12.2 by @dependabot in https://github.com/soxoj/socid-extractor/pull/150

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.0.25...v0.0.26

## [0.0.25] - 2023-07-24
* Added memory.lol by @soxoj in https://github.com/soxoj/socid-extractor/pull/156

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.0.24...v0.0.25

## [0.0.24] - 2023-07-07
* Added aparat.com, added list of methods by @soxoj in https://github.com/soxoj/socid-extractor/pull/116
* Bump pytest from 6.2.5 to 7.1.2 by @dependabot in https://github.com/soxoj/socid-extractor/pull/126
* Update beautifulsoup4 requirement from ~=4.10.0 to ~=4.11.1 by @dependabot in https://github.com/soxoj/socid-extractor/pull/125
* Some tests and TikTok parsing fixed by @soxoj in https://github.com/soxoj/socid-extractor/pull/127
* Added UnstoppableDomains parser for Maigret by @soxoj in https://github.com/soxoj/socid-extractor/pull/154

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.0.23...v0.0.24

## [0.0.23] - 2022-01-02
* Accelerated module import time by @soxoj in https://github.com/soxoj/socid-extractor/pull/104
* Reddit, Twitch and Last.fm fixes by @soxoj in https://github.com/soxoj/socid-extractor/pull/105
* September update by @cyb3rk0tik in https://github.com/soxoj/socid-extractor/pull/106
* Bump pytest-xdist from 2.2.1 to 2.4.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/107
* Bump pytest-rerunfailures from 9.1.1 to 10.2 by @dependabot in https://github.com/soxoj/socid-extractor/pull/108
* Tests fixes by @soxoj in https://github.com/soxoj/socid-extractor/pull/109
* Fixes by @soxoj in https://github.com/soxoj/socid-extractor/pull/110
* Bump pytest-xdist from 2.4.0 to 2.5.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/111
* Added VK foaf page check by @soxoj in https://github.com/soxoj/socid-extractor/pull/113
* Update beautifulsoup4 requirement from ~=4.9.1 to ~=4.10.0 by @dependabot in https://github.com/soxoj/socid-extractor/pull/114

**Full Changelog**: https://github.com/soxoj/socid-extractor/compare/v0.0.22...v0.0.23

## [0.0.22] - 2021-06-23
* added Tinder, Disqus API and ifunny.co
* fixed Twitter scraping from CLI
* extended My.Mail.ru extractor
* improved tests

## [0.0.21] - 2021-05-31
* added ICQ, Pastebin, Periscope, Paypal, Imgur API
* improved Google Docs extractors
* fixed Yandex service processing
* added cookiejar support

## [0.0.20] - 2021-05-15
* fixed email-to-username postprocessor bug
* added yandex-username-to-email postprocessor

## [0.0.19] - 2021-05-12
* non-json transforms
* added Weibo and Trello
* added username-from-email extractor
* added Yelp

## [0.0.18] - 2021-05-04
* fixed and improved Behance
* improved image links extraction

## [0.0.17] - 2021-04-18
* fixed Yandex, Telegram & Facebook

## [0.0.16] - 2021-03-30
* removed account matching functionality and heavy dependencies
* improved Gravatar

## [0.0.15] - 2021-03-21
* added URLs mutation logic
* added Google Docs API
* added uID.me and uCoz sites

## [0.0.14] - 2021-03-18
* improved StackOverflow
* added Disqus API and Yandex.O

## [0.0.13] - 2021-03-14
* added Gravatar hash extractors
* improved Facebook parsing
* fixed tests

## [0.0.12] - 2021-02-22
* updated requirements

## [0.0.11] - 2021-02-18
* added Linktree, Spotify
* added Twitch, Launchpad
* added Last.fm, Ask.fm
* improved Steam, Habrahabr
* fixed tests

## [0.0.10] - 2021-02-15
* updated setup requirements
* improved Twitter extractor

## [0.0.9] - 2021-02-05
* added Yandex.Music API, 1x.com
* improved errors catching

## [0.0.8] - 2021-02-03
* added Yandex.Messenger

## [0.0.7] - 2021-01-31
* added Tumblr (default theme) and Yandex.Market

## [0.0.6] - 2021-01-31
* updated Yandex services extractors (again)

## [0.0.5] - 2021-01-31
* updated Yandex services extractors

## [0.0.4] - 2021-01-16
* actualized Vimeo and VK

## [0.0.3] - 2021-01-15
* actualized Twitter
