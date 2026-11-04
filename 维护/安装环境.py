"""在当前项目内创建Python环境；换电脑后重新运行，不复制.venv。"""
import argparse
from pathlib import Path
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]


def installation_commands(root, *, with_bloomberg=False):
    root = Path(root).resolve()
    python = root/'.venv'/('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    commands = [[str(python), '-m', 'pip', 'install', '--upgrade', 'pip'],
                [str(python), '-m', 'pip', 'install', '-r', str(root/'requirements.txt')]]
    if with_bloomberg:
        commands.append([str(python), '-m', 'pip', 'install', '-r', str(root/'requirements-bloomberg.txt')])
    commands.append([str(python), '-m', 'ipykernel', 'install', '--user', '--name', 'tail-index',
                     '--display-name', 'Tail_Index (.venv)'])
    return commands


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bloomberg', action='store_true', help='同时从彭博官方仓库安装SDK')
    args = parser.parse_args()
    for relative in ('输入/成交回报','输入/GAMS','输出','缓存/网站','缓存/行情','缓存/汇率'):
        (ROOT/relative).mkdir(parents=True,exist_ok=True)
    if sys.version_info < (3, 11):
        raise SystemExit('需要Python 3.11或以上；建议使用3.13的64位版本。')
    folder = ROOT/'.venv'
    if folder.is_symlink() or not folder.resolve().is_relative_to(ROOT):
        raise SystemExit('.venv必须位于本项目内。')
    venv.EnvBuilder(with_pip=True).create(folder)
    for command in installation_commands(ROOT, with_bloomberg=args.bloomberg):
        subprocess.run(command, cwd=ROOT, check=True)
    print('安装完成。Notebook选择 Tail_Index (.venv)。')
    print('自检：', folder/('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python'), '维护/验证.py')


if __name__ == '__main__':
    main()
