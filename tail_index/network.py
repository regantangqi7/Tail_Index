"""Verified HTTPS context shared by public quote, FX and index-material clients."""
import os
from pathlib import Path
import ssl
from urllib.error import URLError
from urllib.parse import urlsplit


def https_context():
    """Use OS trust plus certifi and explicitly configured enterprise CA bundles.

    No request disables hostname or certificate verification. The additional bundles
    augment the system trust store, including the Windows trusted roots.
    """
    context=ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        pass  # User's operating-system certificate store remains verified.
    else:
        # Load PEM content; works even when the package path contains Chinese characters.
        context.load_verify_locations(cadata=Path(certifi.where()).read_text(encoding='ascii'))
    seen=set()
    for name in ('TAIL_INDEX_CA_FILE','REQUESTS_CA_BUNDLE','CURL_CA_BUNDLE'):
        value=os.environ.get(name)
        if not value: continue
        path=Path(os.path.expandvars(value)).expanduser()
        if path in seen: continue
        seen.add(path)
        try:
            if path.is_dir():
                context.load_verify_locations(capath=str(path))
            elif path.is_file():
                context.load_verify_locations(cafile=str(path))
            else:
                raise FileNotFoundError(str(path))
        except (OSError,ssl.SSLError) as exc:
            raise ValueError(f'{name} 指定的证书信任库不可读取或无效，请核对公司批准的CA文件/目录') from exc
    return context


def certificate_error(url,error):
    """Improve diagnostics without changing certificate verification or fallback rules."""
    reason=getattr(error,'reason',error)
    if isinstance(reason,ssl.SSLCertVerificationError):
        host=urlsplit(url).hostname or 'HTTPS站点'
        return URLError(f'{host} HTTPS证书验证失败（{reason}）；请检查Anaconda/Windows信任库，'
                        '更新certifi，或由IT提供批准的PEM证书并设置TAIL_INDEX_CA_FILE。'
                        '保持HTTPS证书校验；历史汇率可复制同估值日已校验的缓存。')
    return error
