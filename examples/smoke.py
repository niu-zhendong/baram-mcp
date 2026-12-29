"""Exercise the stdio server against a temporary synthetic case. No solver is used."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    with tempfile.TemporaryDirectory() as temp:
        case = Path(temp).resolve() / 'demo'
        system = case / 'system'
        system.mkdir(parents=True)
        (system / 'controlDict').write_text(
            'application simpleFoam;\nstartFrom latestTime;\nendTime 500;\n', encoding='ascii')
        requests = [
            {'id': 1, 'method': 'initialize', 'params': {'protocolVersion':'2025-06-18',
                'capabilities':{},'clientInfo':{'name':'smoke','version':'1'}}},
            {'method': 'notifications/initialized'},
            {'id': 2, 'method': 'tools/list'},
            {'id': 3, 'method': 'tools/call', 'params': {'name':'case_status','arguments':{}}},
        ]
        data = ''.join(json.dumps({'jsonrpc':'2.0',**msg}) + '\n' for msg in requests)
        child = subprocess.run([sys.executable,'-B','-m','baram_mcp','--case',str(case)],
                               input=data.encode('utf8'),stdout=subprocess.PIPE,check=True,timeout=20,
                               creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        hello, tools, answer = [json.loads(line)['result'] for line in child.stdout.splitlines()]
        if answer['isError'] or answer['structuredContent']['application'] != 'simpleFoam':
            raise RuntimeError('Unexpected case response')
        print(hello['serverInfo']['name'],hello['serverInfo']['version'])
        print('Tools:', ', '.join(tool['name'] for tool in tools['tools']))
        print('Application:',answer['structuredContent']['application'])


if __name__ == '__main__':
    main()
