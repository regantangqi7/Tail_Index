"""环境自检不读取交易数据；默认不联网，彭博连接检查须显式指定。"""
import importlib
from importlib import metadata
from pathlib import Path
import re
import socket
import sys
import tomllib


def check_environment(root=None, *, require_bloomberg=False):
    root = Path(root or Path(__file__).resolve().parents[1]).resolve()
    project = tomllib.loads((root/'pyproject.toml').read_text(encoding='utf-8'))['project']
    checks = [{'name':'Python >=3.11', 'ok':sys.version_info >= (3,11), 'required':True,
               'detail':sys.version.split()[0]}]
    for requirement in project['dependencies']:
        match = re.fullmatch(r'([\w-]+)(>=|==)(\d+(?:\.\d+)*)', requirement)
        if not match:
            raise ValueError(f'环境自检尚未定义该依赖规则：{requirement}')
        name, operator, minimum = match.groups()
        try:
            installed = metadata.version(name)
            version = tuple(int(v) for v in re.match(r'\d+(?:\.\d+)*', installed)[0].split('.'))
            expected = tuple(int(v) for v in minimum.split('.'))
            importlib.import_module('IPython' if name.lower() == 'ipython' else name.replace('-', '_'))
            ok, detail = (version == expected if operator == '==' else version >= expected), installed
        except (metadata.PackageNotFoundError, ImportError, OSError, ValueError, AttributeError) as error:
            ok, detail = False, f'{type(error).__name__}；请运行安装环境脚本'
        checks.append({'name':requirement, 'ok':ok, 'required':True, 'detail':detail})
    try:
        importlib.import_module('blpapi')
        available, detail = True, metadata.version('blpapi')
    except (metadata.PackageNotFoundError, ImportError, OSError) as error:
        available, detail = False, f'{type(error).__name__}；需要行情时安装requirements-bloomberg.txt'
    checks.append({'name':'Bloomberg SDK', 'ok':available, 'required':require_bloomberg, 'detail':detail})
    if require_bloomberg:
        try:
            with socket.create_connection(('localhost', 8194), timeout=2):
                connected, detail = True, 'localhost:8194端口可达；尚未验证行情权限'
        except OSError as error:
            connected, detail = False, f'{type(error).__name__}；请在此电脑登录彭博终端并开启Desktop API'
        checks.append({'name':'Bloomberg端口', 'ok':connected, 'required':True, 'detail':detail})
    return {'project':str(root), 'python':sys.executable,
            'ok':all(row['ok'] for row in checks if row['required']),
            'network_checked':require_bloomberg, 'checks':checks}
