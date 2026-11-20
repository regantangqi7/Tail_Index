from unittest import TestCase
import pandas as pd


class IndexCloseTests(TestCase):
    def test_solactive_requires_the_requested_date_and_exact_code(self):
        from tail_index.index_closes import solactive_close
        f=pd.DataFrame([{'Calculation Date':'20261119','Index BBG Ticker':'SOLX6T','Index Value':'101.27','Currency':'USD'},
                        {'Calculation Date':'20261119','Index BBG Ticker':'SOLX6N','Index Value':'98.73','Currency':'USD'}])
        self.assertAlmostEqual(solactive_close(f,'SOLX6T','20261119'),101.27)
        with self.assertRaises(ValueError):solactive_close(f,'SOLX6T','20261120')

    def test_msci_close_validates_same_day_metadata_and_unrounded_net_point(self):
        from tail_index.index_closes import msci_close
        metadata=pd.DataFrame([{'Calculation Date':'20261119','Index Bloomberg Ticker':'NU123',
          'Index Return Type':'net','MSCI Index Code':'123','Security Ticker':'AAA UW Equity',
          'Price':'50','Foreign Exchange Rate':'1'}])
        verification=pd.DataFrame([{'MSCI Index Code':'123','Security Ticker':'AAA UW Equity','Price':'50',
          'Foreign Exchange Rate':'1','Effective End Day Nb of Shares':'1000','Fraction of Shares Valid':'2.5',
          'Index in USD':'125','Index Divisor USD':'400','Index in USD [net]':'125','Index Divisor USD [net]':'400'}])
        self.assertEqual(msci_close(metadata,verification,'NU123','20261119'),125)
        gross=metadata.assign(**{'Index Return Type':'grs'})
        gross_verification=verification.rename(columns=lambda c:c.replace('[net]','[grs]'))
        self.assertEqual(msci_close(gross,gross_verification,'NU123','20261119'),125)
        with self.assertRaisesRegex(ValueError,'日期'):msci_close(metadata,verification,'NU123','20261120')
        verification['Price']='51'
        with self.assertRaisesRegex(ValueError,'价格'):msci_close(metadata,verification,'NU123','20261119')
