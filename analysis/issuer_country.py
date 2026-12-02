"""Resolve the issuer's headquarters, separately from the listing and profile country."""
from datetime import date, timedelta
import re
import unicodedata

import requests


# Reviewed principal executive offices. CIK is stable across ticker reuse.
# Entries are dated and fall back to the registry when due for review.
REVIEWED = date(2026, 12, 2)
FILINGS = {
    '1792030': ('IL', 'CA', '000117891326001877/zk2634906.htm'),
    '2018222': ('HK', 'KY', '000149315226036823/form6-k.htm'),
    '1876766': ('CN', None, '000118518526005265/licn6k111026.htm'),
    '1894525': ('US', 'US', '000121390026105484/ea0307269-8k_apimeds.htm'),
    '1577552': ('HK', 'KY', '000119312526231755/baba-20260331.htm'),
}


def country_code(value):
    code = str(value or '').strip().upper()
    return code if re.fullmatch('[A-Z]{2}', code) and code not in ('XX','ZZ') else None


def entity_name(name):
    return ''.join(char for char in unicodedata.normalize('NFKC', name or '').casefold() if char.isalnum())


def issuer_country(profile):
    result = {'country': None, 'profile_country': country_code(profile.get('country')), 'basis': 'unverified'}
    if profile.get('isEtf') or profile.get('isFund'):
        return {**result, 'basis': 'fund'}
    cik = str(profile.get('cik') or '').lstrip('0')
    if cik in FILINGS and REVIEWED <= date.today() <= REVIEWED + timedelta(days=365):
        hq, domicile, document = FILINGS[cik]
        if cik == '1577552':
            # The cover names the holding company; Item 4 names the operating businesses.
            result['main_operations_country'] = 'CN'
        return {**result, 'country': hq, 'basis': 'filing', 'incorporation_country': domicile,
                'source_url': f'https://www.sec.gov/Archives/edgar/data/{cik}/{document}',
                'reviewed_at': REVIEWED.isoformat()}

    isin = profile.get('isin') or ''
    company = entity_name(profile.get('companyName'))
    if not company or not re.fullmatch('[A-Z]{2}[A-Z0-9]{9}[0-9]', isin):
        return result
    try:
        response = requests.get('https://api.gleif.org/api/v1/lei-records',
                                params={'filter[isin]': isin, 'page[size]': 2}, timeout=3)
        response.raise_for_status()
        payload = response.json()
        if payload['meta']['pagination']['total'] != 1 or len(payload['data']) != 1:
            return result
        record = payload['data'][0]
        attributes = record['attributes']
        entity = attributes['entity']
        registration = attributes['registration']
        names = [entity['legalName'], *(entity.get('otherNames') or []),
                 *(entity.get('transliteratedOtherNames') or [])]
        if (entity['status'] != 'ACTIVE' or registration['status'] != 'ISSUED'
                or company not in {entity_name(name.get('name')) for name in names}):
            return result
        hq = country_code(entity['headquartersAddress']['country'])
        lei = record['id']
        if hq and re.fullmatch('[A-Z0-9]{20}', lei):
            return {**result, 'country': hq, 'basis': 'registry',
                    'source_url': 'https://search.gleif.org/#/record/'+lei,
                    'source_updated_at': registration['lastUpdateDate'][:10]}
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        result['basis'] = 'registry_unavailable'
    return result
