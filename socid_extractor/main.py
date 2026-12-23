import html as html_module
import logging
from http.cookies import SimpleCookie
from urllib.parse import urlparse

from .schemes import *
from .postprocessor import POSTPROCESSORS
from .utils import parse_cookies

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36',
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
}

# Transforms and field lambdas run over untrusted page content, so these all
# mean "this scheme does not fit this page" — never "abandon the page".
# ValueError is in here for json.loads on a capture that is not JSON (its
# JSONDecodeError subclasses it), for parse_datetime on a value whose length
# matches a timestamp but whose content does not, and for helpers that raise
# it deliberately.
PROCESS_ERRORS = (AttributeError, KeyError, IndexError, TypeError, ValueError)


def request_headers_for(url):
    """Headers the schemes ask for when fetching this URL: a scheme lists the
    hosts in 'request_hosts' (subdomains included) and what to send in
    'request_headers', e.g. a User-Agent a site does not answer with a 403."""
    host = (urlparse(url).hostname or '').lower()
    found = {}
    for scheme_data in schemes.values():
        hosts = scheme_data.get('request_hosts') or ()
        if any(host == h or host.endswith('.' + h) for h in hosts):
            found.update(scheme_data.get('request_headers') or {})
    return found


def parse(url, cookies_str='', timeout=10, headers={}):
    cookies = parse_cookies(cookies_str)
    # the defaults, then what the schemes ask for this host, then the caller's
    req_headers = dict(HEADERS)
    req_headers.update(request_headers_for(url))
    req_headers.update(headers)
    logging.debug(req_headers)

    import requests
    page = requests.get(url, headers=req_headers, cookies=cookies, allow_redirects=True, timeout=(timeout, timeout))
    logging.debug('Server response: \'%s\'', page.text)
    logging.debug('Status code: %d', page.status_code)
    return page.text, page.status_code


def mutate_url(url):
    mutate_results = []
    for scheme_name, scheme_data in schemes.items():
        mutations_list = scheme_data.get('url_mutations')
        if not mutations_list:
            continue
        for mutation in mutations_list:
            from_regexp = mutation['from']
            url_match = re.search(from_regexp, url)
            if not url_match:
                continue
            components = url_match.groupdict()
            mutate_results.append((
                mutation['to'].format(**components),
                mutation.get('headers', set())
            ))
    return mutate_results


def transform(scheme_data, extracted_data, request_url=None):
    for t in scheme_data.get('transforms', []):
        try:
            if scheme_data.get('transform_needs_url'):
                extracted_data = t(extracted_data, request_url)
            else:
                extracted_data = t(extracted_data)
        except PROCESS_ERRORS as e:
            logging.debug(f'Transform error: {e}')
            extracted_data = {}
    return extracted_data


def map_fields(scheme_data, transformed_data):
    values = {}
    for name, get_field in scheme_data['fields'].items():
        try:
            value = get_field(transformed_data)
            values[name] = str(value) if value not in (None, [], {}) else ''
        except PROCESS_ERRORS as e:
            logging.debug(f'Unable to extact field {name}: {e}')
    return values


def _extract_by_schemes(page, request_url=None):
    for scheme_name, scheme_data in schemes.items():
        flags = scheme_data['flags']
        found = all([flag in page for flag in flags])

        if found:
            logging.info('%s has been detected' % scheme_name)
            if 'message' in scheme_data:
                logging.info(scheme_data['message'])
        else:
            continue

        use_regexp_group = 'regex' in scheme_data
        use_html_parser = 'bs' in scheme_data
        bs_parser_type = scheme_data.get('parser_type', 'html.parser')

        if not any([use_regexp_group, use_html_parser]):
            logging.info('Could not extract!')

        values = {}

        if use_regexp_group:
            regexp_group = re.search(scheme_data['regex'], page, re.MULTILINE)
            if not regexp_group:
                logging.debug('Unable to extract with regexp!')
                continue

            if scheme_data.get('extract_json', False):
                extracted = regexp_group.group(1)
                logging.debug('Extracted: %s', extracted)

                transformed = transform(scheme_data, extracted, request_url=request_url)

                if not isinstance(transformed, str):
                    # a transform hit PROCESS_ERRORS and gave up; that is this
                    # scheme's problem, not a reason to fail the whole page
                    logging.debug('Transform did not produce JSON, skipping scheme')
                    continue

                try:
                    json_data = json.loads(transformed)
                except PROCESS_ERRORS as e:
                    # the capture is not valid JSON: this scheme missed, and
                    # the other schemes still get their turn on this page
                    logging.debug('Scheme %s: %s', scheme_name, e)
                    continue

                if json_data == {}:
                    logging.debug('Unabled to extract json!')
                    continue

                loaded_json_str = json.dumps(json_data, indent=4, sort_keys=True)

                logging.debug(loaded_json_str)
                if logging.root.level == logging.DEBUG:
                    with open('debug_extracted.json', 'w') as f:
                        f.write(loaded_json_str)

                values = map_fields(scheme_data, json_data)
            else:
                groupdict = regexp_group.groupdict()
                if groupdict:
                    values = {}
                    for k, v in groupdict.items():
                        if k.endswith('_raw'):
                            base = k[:-4]
                            if not values.get(base):
                                values[base] = v
                        else:
                            if not values.get(k):
                                values[k] = v
                else:
                    extracted = regexp_group.group(1)
                    logging.debug('Extracted: %s', extracted)

                    transformed_data = transform(scheme_data, extracted, request_url=request_url)
                    values = map_fields(scheme_data, transformed_data)

        if use_html_parser:
            from bs4 import BeautifulSoup as bs
            soup = bs(page, bs_parser_type)
            for name, get_field in scheme_data['fields'].items():
                try:
                    value = get_field(soup)
                    values[name] = str(value) if value != None else ''
                except PROCESS_ERRORS as e:
                    logging.debug(f'BS extract error: {e}')

        for p in POSTPROCESSORS:
            try:
                additonal_data = p(values).process()
                values.update(additonal_data)
            except PROCESS_ERRORS as e:
                logging.debug('Postprocess error: ', e)

        result = {a: html_module.unescape(b) if isinstance(b, str) else b
                  for a, b in values.items() if b or type(b) == bool}
        if result:
            result['_extractor'] = scheme_name
        return result

    # all schemes have been checked
    return {}


def extract(page, use_ai_fallback=False, request_url=None):
    result = _extract_by_schemes(page, request_url=request_url)
    # A falsy result means no scheme matched, or one matched but extracted
    # nothing (main.py's in-loop empty return) — both are fallback triggers.
    if result or not use_ai_fallback:
        return result
    from .ai_fallback import extract_with_ai  # lazy: `openai` is an optional [ai] extra
    return extract_with_ai(page)
