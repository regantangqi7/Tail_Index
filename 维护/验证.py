"""维护用：环境与离线业务回归；不下载行情，不生成正式委托。"""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tail_index.doctor import check_environment

if __name__=='__main__':
    env = check_environment(ROOT)
    for item in env['checks']:
        print(('通过' if item['ok'] else '缺少'),item['name'],item['detail'])
    suite = unittest.defaultTestLoader.discover(str(ROOT/'测试'))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(0 if env['ok'] and result.wasSuccessful() else 1)
