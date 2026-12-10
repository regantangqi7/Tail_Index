from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from tail_index import api, fx


class MultiCurrencyQuotaTests(unittest.TestCase):
    def test_mixed_jpy_usd_uses_rows_local_fx_and_market(self):
        from tail_index.website import update_website
        from test_website import Session

        day = '20261026'
        mixed = 'SOLMIXN'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = Session()
            for item in session.directory['files'][:2]:
                if item['name'].startswith('A_'):
                    raw = '证券代码,证券简称,清单股数,调整后开盘参考价\n000660 KP Equity,KR,2,10000\n'.encode()
                else:
                    raw = ('证券代码,证券简称,清单股数,调整后开盘参考价\n'
                           '285A JT Equity,JP,2,1000\n285A UW Equity,US,1,10\n').encode()
                    item['name'] = mixed + '_指数计算清单_20261023.csv'
                    item['path'] = item['dir'] + '/' + item['name']
                item['size'] = len(raw)
                session.files[item['path']] = raw
            update_website(day, root/'缓存/网站', session=session)
            gams = root/'GAMS.xlsx'
            pd.DataFrame([
                ('285A', '东交所', 960),
                ('285A', '纳斯达克', 10000),
                (660, '韩国交易所', 1075),
            ], columns=['证券代码','市场名称','理论可用']).to_excel(gams, index=False)
            reports = root/'输入/成交回报'
            reports.mkdir(parents=True)
            swaps = pd.DataFrame([
                (mixed, mixed, '买入开仓', 10, 160, 1600, '客户甲', 'USD'),
                ('A', 'A', '买入开仓', 10, 20000, 200000, '客户甲', 'KRW'),
                ('A', 'A', '卖出平仓', 2, 30000, 60000, '客户甲', 'KRW'),
            ], columns=['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手','币种'])
            report = reports/'跨境收益互换成交回报20261026_隔夜.xlsx'
            swaps.to_excel(report,sheet_name='隔夜成交回报',index=False)
            pd.DataFrame([
                (day,'1','报单委托','285A','东交所','买入',20,20,20000,mixed+'_1','JPY'),
                (day,'2','报单委托','285A','纳斯达克','买入',10,10,100,mixed+'_1','USD'),
            ], columns=['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量',
                        '成交数量','成交金额','备注','币种']).to_excel(reports/'境外现货委托明细20261026.xlsx', index=False)
            # 日股股数×JPY价、韩股股数×KRW价分别折人民币；美股同代码额度需要由市场区分。
            records = {'USD': {'rate': '7.2', 'base': 'USD', 'quote': 'CNY'},
                       'JPY': {'rate': '.048', 'base': 'JPY', 'quote': 'CNY'},
                       'KRW': {'rate': '.005', 'base': 'KRW', 'quote': 'CNY'}}
            with patch('tail_index.fx.quota_cny_rate', side_effect=lambda c, **_: records[c]):
                result = api.quota(root, day, gams_file=gams, output_dir=root)
            totals = result.tables['额度总览'].set_index('指数代码')
            self.assertEqual(totals.loc[mixed, '可新增份数'], 10)
            self.assertEqual(totals.loc[mixed, '可新增金额（CNY）'], 1680)
            self.assertEqual(totals.loc[mixed, '成分报价币种'], 'JPY、USD')
            self.assertEqual(totals.loc[mixed, '指数币种'], 'USD')
            self.assertEqual(totals.loc['A', '可新增份数'], 10)
            self.assertEqual(totals.loc['A', '可新增金额（CNY）'], 1000)
            positions = result.tables['库存成本占用'].set_index('指数代码')
            self.assertEqual(positions.loc[mixed, '已占用成本CNY'], 11520)
            self.assertEqual(positions.loc['A', '已占用成本CNY'], 800)
            self.assertIn('混合币种额度库存',result.tables['来源文件']['类型'].values)
            swaps.loc[swaps['代码'].eq(mixed),'币种'] = None
            swaps.to_excel(report,sheet_name='隔夜成交回报',index=False)
            with patch('tail_index.fx.quota_cny_rate', side_effect=lambda c, **_: records[c]):
                with self.assertRaisesRegex(ValueError,mixed+'.*明确填写.*币种'):
                    api.quota(root,day,gams_file=gams,output_dir=root)

    def test_tencent_jpy_uses_one_yen_not_one_hundred_yen(self):
        payload = ('v_fxJPYCNY="310~百日元人民币~JPYCNY~4~0~20261210170500";'
                   'v_fxCNYJPY="310~人民币日元~CNYJPY~25~0~20261210170500";').encode('gbk')
        with patch('tail_index.tencent.get_bytes', return_value=payload):
            record = fx.quota_cny_rate('JPY', now='2026-12-10T09:06:00Z')
        self.assertEqual(Decimal(str(record['rate'])), Decimal('.04'))
        self.assertEqual((record['base'], record['quote']), ('JPY', 'CNY'))

    def test_historical_krw_uses_same_day_ecb_cross(self):
        payload = ('KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE\n'
                   'EXR.D.CNY.EUR.SP00.A,D,CNY,EUR,SP00,A,2026-12-09,8\n'
                   'EXR.D.KRW.EUR.SP00.A,D,KRW,EUR,SP00,A,2026-12-09,1600\n').encode()
        with patch('tail_index.fx._get_ecb_bytes', return_value=payload):
            record = fx.quota_cny_rate('KRW', as_of='20261209', now='2026-12-10T09:06:00Z')
        self.assertEqual(Decimal(str(record['rate'])), Decimal('.005'))
        self.assertEqual(record['quote_date'], '2026-12-09')
        self.assertEqual((record['base'], record['quote']), ('KRW', 'CNY'))

    def test_live_krw_can_use_ecb_daily_download_if_yahoo_is_unavailable(self):
        xml = (b'<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" '
               b'xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube>'
               b'<Cube time="2026-12-09"><Cube currency="CNY" rate="8"/>'
               b'<Cube currency="KRW" rate="1600"/></Cube></Cube></gesmes:Envelope>')
        with patch('tail_index.fx._yfinance_cny',side_effect=RuntimeError('Yahoo报价不可用')), \
             patch('tail_index.fx._get_ecb_bytes',return_value=xml) as request:
            record = fx.quota_cny_rate('KRW', now='2026-12-10T09:06:00Z')
        self.assertTrue(request.call_args.args[0].endswith('/eurofxref-daily.xml'))
        self.assertEqual(Decimal(str(record['rate'])),Decimal('.005'))
        self.assertEqual(record['quote_date'],'2026-12-09')
