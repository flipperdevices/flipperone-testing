"""Print the RouterOS import script for the lab Wi-Fi lease watchdog."""

from pathlib import Path

NAME = 'fo-wifi-lease-watchdog'
SOURCE = (Path(__file__).resolve().parents[1] /
          'src/fone_testing/infrastructure/equipment/mikrotik/routeros/lease-watchdog.rsc')


def quote(source):
    return '"' + source.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('\n', '\\n') + '"'


def main():
    print(':do {')
    print(f':if ([:len [/system/script/find where name="{NAME}"]]>0 || '
          f'[:len [/tool/netwatch/find where name="{NAME}"]]>0) do={{:error "Wi-Fi watchdog already installed"}}')
    print(f'/system/script/add name="{NAME}" policy=read,write,test source={quote(SOURCE.read_text())}')
    print(':onerror err in={')
    print(f'/tool/netwatch/add name="{NAME}" host=127.0.0.1 type=simple interval=1s timeout=500ms '
          f'start-delay=1s startup-delay=1s comment="{{}}" '
          f'test-script={quote(f"/system/script/run {NAME} use-script-permissions")}')
    print(f'}} do={{/system/script/remove [find where name="{NAME}"]; :error $err}}')
    print('}')


if __name__ == '__main__':
    main()
