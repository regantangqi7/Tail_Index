from unittest import TestCase
import pandas as pd


class IndexCloseTests(TestCase):
    def test_solactive_requires_the_requested_date_and_exact_code(self):
        from tail_index.index_closes import solactive_close
        f=pd.DataFrame([{'Calculation Date':'20261119','Index BBG Ticker':'SOLX6T','Index Value':'101.27','Currency':'USD'},
                        {'Calculation Date':'20261119','Index BBG Ticker':'SOLX6N','Index Value':'98.73','Currency':'USD'}])
        self.assertAlmostEqual(solactive_close(f,'SOLX6T','20261119'),101.27)
        with self.assertRaises(ValueError):solactive_close(f,'SOLX6T','20261120')

    def msci_frames(self):
        metadata=pd.DataFrame([{'Calculation Date':'20261119','Index Bloomberg Ticker':'NU123',
          'Index Return Type':'net','MSCI Index Code':'123','Security Ticker':'AAA UW Equity',
          'Price':'50','Foreign Exchange Rate':'1'}])
        verification=pd.DataFrame([{'MSCI Index Code':'123','Security Ticker':'AAA UW Equity','Price':'50',
          'Foreign Exchange Rate':'1','Effective End Day Nb of Shares':'1000','Fraction of Shares Valid':'2.5',
          'Index in USD':'125','Index Divisor USD':'400','Index in USD [net]':'125','Index Divisor USD [net]':'400'}])
        return metadata,verification

    def test_msci_close_validates_same_day_metadata_and_unrounded_net_point(self):
        from tail_index.index_closes import msci_close
        metadata,verification=self.msci_frames()
        self.assertEqual(msci_close(metadata,verification,'NU123','20261119'),125)
        gross=metadata.assign(**{'Index Return Type':'grs'})
        gross_verification=verification.rename(columns=lambda c:c.replace('[net]','[grs]'))
        self.assertEqual(msci_close(gross,gross_verification,'NU123','20261119'),125)
        with self.assertRaisesRegex(ValueError,'日期'):msci_close(metadata,verification,'NU123','20261120')
        verification['Price']='51'
        with self.assertRaisesRegex(ValueError,'价格'):msci_close(metadata,verification,'NU123','20261119')

    def test_msci_accepts_spot_fx_name_in_either_source(self):
        from tail_index.index_closes import msci_close
        metadata,verification=self.msci_frames()
        rename={'Foreign Exchange Rate':'Spot FX Rate'}
        for weights,check in [(metadata.rename(columns=rename),verification),
                              (metadata,verification.rename(columns=rename)),
                              (metadata.rename(columns=rename),verification.rename(columns=rename))]:
            with self.subTest(weights=tuple(weights),check=tuple(check)):
                self.assertEqual(msci_close(weights,check,'NU123','20261119'),125)
        verification['Spot FX Rate']='1.00'
        self.assertEqual(msci_close(metadata,verification,'NU123','20261119'),125)

    def test_msci_rejects_conflicting_fx_aliases_or_source_values(self):
        from tail_index.index_closes import msci_close
        metadata,verification=self.msci_frames()
        verification['Spot FX Rate']='1.01'
        with self.assertRaisesRegex(ValueError,'字段冲突'):
            msci_close(metadata,verification,'NU123','20261119')
        with self.assertRaisesRegex(ValueError,'汇率与验证文件不一致'):
            msci_close(metadata,verification.drop(columns='Foreign Exchange Rate'),'NU123','20261119')
