import unittest
from unittest.mock import patch

import requests

from analysis import issuer_country as countries


class IssuerCountryTests(unittest.TestCase):
    def test_reviewed_filing_uses_issuer_id_and_expires(self):
        profile = dict(symbol='IMCC', country='CA', cik='0001792030')
        with patch.object(countries,'date') as clock:
            clock.today.return_value = countries.REVIEWED
            result = countries.issuer_country(profile)
            self.assertEqual((result['country'],result['incorporation_country']),('IL','CA'))
            group = countries.issuer_country(dict(country='CN',cik='0001577552'))
            self.assertEqual((group['country'],group['main_operations_country'],group['incorporation_country']),('HK','CN','KY'))
            self.assertEqual(countries.issuer_country({**profile,'cik':'999'})['country'],None)
            clock.today.return_value += countries.timedelta(days=366)
            self.assertIsNone(countries.issuer_country(profile)['country'])

    @patch('analysis.issuer_country.requests.get')
    def test_registry_uses_headquarters_of_matching_issuer(self,get):
        profile = dict(companyName='Apple Inc.',country='US',isin='US0378331005')
        entity = dict(legalName={'name':'Apple Inc.'},status='ACTIVE',
                      headquartersAddress={'country':'US'},legalAddress={'country':'CA'})
        registration = dict(status='ISSUED',lastUpdateDate='2026-03-03')
        row = dict(id='HWUPKR0MPOU8FGXBT394',attributes=dict(entity=entity,registration=registration))
        pagination = dict(total=1)
        get.return_value.json.return_value = dict(data=[row],meta=dict(pagination=pagination))
        self.assertEqual(countries.issuer_country(profile)['country'],'US')
        self.assertEqual(get.call_args.kwargs['params']['filter[isin]'], profile['isin'])
        self.assertIsNone(countries.issuer_country({**profile,'companyName':'ADR depositary'})['country'])
        pagination['total']=2
        self.assertIsNone(countries.issuer_country(profile)['country'])
        pagination['total']=1
        registration['status']='LAPSED'
        self.assertIsNone(countries.issuer_country(profile)['country'])
        get.side_effect=requests.Timeout()
        result=countries.issuer_country(profile)
        self.assertEqual((result['country'],result['profile_country'],result['basis']),(None,'US','registry_unavailable'))
        get.reset_mock()
        self.assertEqual(countries.issuer_country({**profile,'isEtf':True})['basis'],'fund')
        get.assert_not_called()
