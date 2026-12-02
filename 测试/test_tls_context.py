import os
import ssl
import unittest
from unittest.mock import patch,MagicMock
from urllib.error import URLError

class TLSContextTests(unittest.TestCase):
    def test_default_context_adds_project_ca_without_disabling_validation(self):
        from tail_index.network import https_context
        empty=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with patch('ssl.create_default_context',return_value=empty),patch.dict(os.environ,{},clear=True):
            ctx=https_context()
        self.assertIs(ctx,empty)
        self.assertGreater(ctx.cert_store_stats()['x509_ca'],0)
        self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_custom_ca_is_additive(self):
        from tail_index.network import https_context
        import certifi
        with patch.dict(os.environ,{'TAIL_INDEX_CA_FILE':certifi.where()},clear=True):
            ctx=https_context()
        self.assertGreater(ctx.cert_store_stats()['x509_ca'],0)
        self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED)

    def test_tencent_and_ecb_shared_verified_context(self):
        from tail_index import tencent
        response=MagicMock()
        response.__enter__.return_value.read.return_value=b'quote'
        with patch.object(tencent,'urlopen',return_value=response) as call:
            self.assertEqual(tencent.get_bytes('https://data-api.ecb.europa.eu/example'),b'quote')
        ctx=call.call_args.kwargs['context']
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED)

    def test_certificate_error_names_host_and_approved_ca_option(self):
        from tail_index import tencent
        err=URLError(ssl.SSLCertVerificationError(1,'unable to get local issuer certificate'))
        with patch.object(tencent,'urlopen',side_effect=err),self.assertRaisesRegex(URLError,'data-api.ecb.europa.eu.*TAIL_INDEX_CA_FILE'):
            tencent.get_bytes('https://data-api.ecb.europa.eu/example')

    def test_site_login_opener_keeps_cookie_and_verified_tls(self):
        from tail_index import indexdata
        from urllib.request import HTTPSHandler,HTTPCookieProcessor
        session=MagicMock();session.open.return_value.url='https://example.com/'
        with patch.object(indexdata.urllib.request,'build_opener',return_value=session) as opener:
            indexdata.login_website('https://example.com',password='test')
        handlers=opener.call_args.args
        self.assertTrue(any(isinstance(h,HTTPCookieProcessor) for h in handlers))
        context=next(h._context for h in handlers if isinstance(h,HTTPSHandler))
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
