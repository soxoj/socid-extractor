# socid_extractor Field Ontology

Standard field names for extraction schemes. When adding a new scheme,
use existing names from this document. Create platform-specific fields
(with a prefix) only when data does not fit any standard category.

## Identity

| Field | Description | API mapping examples |
|-------|-------------|----------------------|
| `uid` | Numeric or string account ID on the platform | `id`, `user_id`, `pk`, `userid`, `steamid`, `did` |
| `username` | Unique login / handle (what appears in URL) | `login`, `screen_name`, `handle`, `slug`, `vanity` |
| `fullname` | Display name | `name`, `displayName`, `display_name`, `full_name`, `screenname`, `personaname` |
| `id` | Alternative to `uid` (legacy, prefer `uid`) | -- |

**Rule:** If the API returns `name` as a display name, map it to `fullname`.
If `name` is a login/handle, map it to `username`.

## Profile

| Field | Description | API mapping examples |
|-------|-------------|----------------------|
| `bio` | Biography / profile description | `description`, `about`, `signature`, `status_message`, `tagline` |
| `image` | Avatar / profile picture URL | `photo`, `avatar`, `profile_pic_url`, `avatar_url`, `profileImageURL` |
| `image_bg` | Background / banner image URL | `banner`, `cover`, `bannerImageURL`, `cover_250_url` |
| `website` | Personal website URL | `url`, `domain_url`, `external_url`, `blog_url` |
| `email` | Public email | -- |
| `iban` | Bank account number a profile publishes to be paid into | bunq.me `alias.iban` |
| `occupation` | Job title / profession | `jobTitle`, `work`, `speciality` |
| `company` | Employer / organization | `company_name`, `organization`, `worksFor` |
| `interests` | Interests / hobbies (free text) | `interest_names` |
| `forums` | Forums / boards the account posted in, as listed with its recent posts | phpBB `viewforum` links |
| `topics` | Titles of the threads behind the account's recent posts | phpBB `viewtopic` links |

## Demographics

| Field | Description | API mapping examples |
|-------|-------------|----------------------|
| `gender` | Gender | `sex` |
| `country` | Country (name) | `country_code` (normalize to name) |
| `country_code` | Country (ISO 3166-1 alpha-2 code) | `countryCode`, `country_code` |
| `city` | City | -- |
| `location` | Location (free text, city+country) | `address` |
| `birthday` | Date of birth | `birth_date`, `dateOfBirth` |

## Dates

| Field | Description | API mapping examples |
|-------|-------------|----------------------|
| `created_at` | Registration / account creation date | `joinedAt`, `registration`, `registration_date`, `history.joined`, `joined` (unix), `created_time` (unix), `createdAt` |
| `updated_at` | Last profile update date | `modifyDate`, `updatedAt` |
| `latest_activity_at` | Last visit / activity / online time | `last_online` (unix), `last_seen_at`, `active`, `last_activity`, `LastActive` |
| `created_ago` | Registration given as an age rather than a date, when that is all the page prints | `Registered 3 years, 2 months ago` |

## Counters

| Field | Description | API mapping examples |
|-------|-------------|----------------------|
| `follower_count` | Followers / subscribers | `followers`, `followers_count`, `followersCount`, `subscribers_count`, `numFollowers` |
| `following_count` | Following / subscriptions | `following`, `friends_count`, `followingCount`, `numFollowing` |
| `posts_count` | Number of posts / publications | `postsCount`, `media_count`, `buzz_count`, `numPosts` |
| `last_posts_count` | Number of recent posts visible on the first page (not the total) | -- |
| `comments_count` | Number of comments | `numPosts` (Disqus counts comments as posts) |
| `likes_count` | Received likes | `numLikesReceived`, `likes_count`, `heartCount` |
| `views_count` | Views | `all_views_count`, `profile_views`, `profile_hits` |
| `videos_count` | Number of videos | `videos_total`, `nb_videos` |
| `photos_count` | Number of photos | `photoCount`, `photos_count` |
| `friends_count` | Friends (mutual relationship) | `totalFriends` |
| `topics_count` | Threads started (forums, where a topic differs from a reply to one) | `bbp-user-topic-count` |
| `replies_count` | Replies written (forums; prefer `comments_count` where the platform calls them comments) | `bbp-user-reply-count` |
| `visits_count` | Number of visits / logins | `CountVisits` |

**Rule:** Always use singular noun + `_count`:
`follower_count` (not `followers_count`), `video_count` / `videos_count`.

## Boolean flags

| Field | Description | API mapping examples |
|-------|-------------|----------------------|
| `is_verified` | Verified account | `verified`, `isVerified`, `has_verified_badge` |
| `is_private` | Private profile | `isPrivate`, `text_post_app_is_private` |
| `is_banned` | Banned account | `isBanned` |
| `is_deleted` | Deleted account | -- |
| `is_suspended` | Suspended account | `suspended` |
| `is_business` | Business account | -- |
| `is_employee` | Platform employee | `isEmployee`, `scratchteam` |
| `is_bot` | Automated account | `bot` |
| `is_locked` | Account requires approval to be followed | `locked` |

**Rule:** Boolean fields start with `is_` and are stored as strings `'True'`/`'False'`.
Never use bare `verified` — always `is_verified`.

**Common mistakes to avoid:**
- `verified` → `is_verified`
- `joined` → `created_at`
- `last_online` → `latest_activity_at`

## Cross-platform links

| Field | Description | API mapping examples |
|-------|-------------|----------------------|
| `links` | List of external links | `socialLinks`, `websites` |
| `social_links` | Linked social accounts (structured) | -- |
| `twitter_username` | Twitter/X handle | `twitterUsername`, `twitter_screen_name` |
| `facebook_uid` | Numeric Facebook ID | Also extracted from `graph.facebook.com/{id}/picture` in avatar URLs |
| `facebook_username` | Facebook username | -- |
| `instagram_username` | Instagram handle | -- |
| `telegram_username` | Telegram handle | -- |
| `vk_username` | VK handle | -- |
| `github_username` | GitHub username | -- |
| `linkedin_username` | LinkedIn handle | `linkedin_url` (extract last path segment) |

## Platform-specific fields

Fields with unique meaning that have no standard equivalent. Use a platform
prefix **only** for such fields:

```
# Correct -- unique platform-specific data:
youtube_channel_id    # UC... format, unique to YouTube
tiktok_id             # differs from username and uid
sec_uid               # TikTok-specific secondary UID
steam_id              # Steam64 ID
gaia_id               # Google Account ID
karma                 # Reddit/Habr/Lesswrong
heart_count           # TikTok
streak                # Duolingo
role                  # rank or account kind on the platform: Moderator, Member, employer
substack_follower_range  # Substack's own coarse band, which it reports
                         # even for profiles that hide the exact count
bestseller_tier       # Substack, the paid-subscriber floor behind the badge
bunq_invite_username  # bunq's own invite handle, either generated
                      # (FirstnameColourAnimal12) or initials + surname
werkspot_kvk_number   # Werkspot, the tradesperson's Dutch chamber of commerce number
tweakers_karma_status # Tweakers, the rank its karma earns ("Karmastatus")
tweakers_subscription # Tweakers, the paid plan shown on the profile ("Abonnement")
partyflock_events_count # Partyflock, parties the member marked as visited
pepper_deals_count    # Pepper (mydealz, hotukdeals, dealabs, ...), deals the member posted
bandcamp_collection_count  # Bandcamp, releases in the fan's collection
bandcamp_wishlist_count    # Bandcamp, releases on the fan's wishlist
bandcamp_following_artists_count  # Bandcamp, artists and labels the fan follows
                                  # (following_count is the fans they follow)
discogs_collection_count   # Discogs, releases in the collection ("In Collection")
discogs_wantlist_count     # Discogs, releases in the wantlist ("In Wantlist")
discogs_contributions_count  # Discogs, database submissions ("Contributed")
discogs_images_count       # Discogs, release images the user uploaded
discogs_lists_count        # Discogs, public lists the user made
digitalocean_questions_count  # DigitalOcean Community, questions asked
genius_annotations_count   # Genius, lyric annotations written
kickstarter_backed_count   # Kickstarter, projects backed
osm_notes_count            # OpenStreetMap, map notes opened
osm_traces_count           # OpenStreetMap, GPS traces uploaded
rubygems_gems_count        # RubyGems, gems the account owns
rubygems_downloads_count   # RubyGems, total downloads of those gems
speedrun_runs_count        # Speedrun.com, runs submitted
strava_subscription        # Strava, the plan behind the profile badge ("Free", "Subscriber")
escapetalk_rooms_count # Escapetalk, escape rooms the member has played
bierista_coins        # Bierista, the site's points for reviews and activity

# Wrong -- should use standard names:
xvideos_user_id       # -> uid
xvideos_username      # -> username
chess_user_id         # -> uid
twitchtracker_username # -> username
```

## API response mapping examples

### JSON API (Bluesky)
```python
'fields': {
    'uid': lambda x: x.get('did'),          # did:plc:... -> uid
    'username': lambda x: x.get('handle'),   # jay.bsky.team -> username
    'fullname': lambda x: x.get('displayName'),
    'bio': lambda x: x.get('description'),
    'image': lambda x: x.get('avatar'),
    'follower_count': lambda x: x.get('followersCount'),
    'following_count': lambda x: x.get('followsCount'),
    'posts_count': lambda x: x.get('postsCount'),
    'created_at': lambda x: x.get('createdAt'),
}
```

### HTML regex (XVideos)
```python
'regex': r'"id_user":(?P<uid>\d+),"username":"(?P<username>[^"]+)","display":"(?P<fullname>[^"]*)"'
         r'[\s\S]*?"sex":"(?P<gender>[^"]*)"'
         r'[\s\S]*?Country:</strong>\s*<span>(?P<country>[^<]*)</span>'
         r'[\s\S]*?Subscribers:</strong>\s*<span>(?P<follower_count>[^<]*)</span>'
         r'[\s\S]*?Signed up:</strong>\s*<span>(?P<created_at>[^(<]*)'
```

### og:meta (Habr)
```python
# og:title = "Name aka username" -> fullname + username
'regex': r'og:title" content="(?P<fullname>.+?) aka (?P<username>\w+)'
```

## When to create a new field

1. Check this document -- is there a standard equivalent?
2. Does the data fit a standard field? -> Use it with mapping in the lambda.
3. Is the data unique to the platform with no equivalent? -> Create with platform prefix.
4. Is the data useful across multiple platforms but not listed here? -> Add it to this document as a new standard field.
