import json
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from io import BytesIO
from deploy.verify_compose import inspect, main

class FakeResponse:
    def __init__(self, obj, status=200):
        self.status = status
        self.data = json.dumps(obj).encode()
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, n): return self.data[:n]


def test_ready():
    with patch('deploy.verify_compose.urlopen', side_effect=[FakeResponse({'status':'ok'}), FakeResponse({'status':'ready','checks':{'jobs_db':True,'worker':True}})]):
        assert main([]) == 0


def test_unavailable():
    with patch('deploy.verify_compose.urlopen', side_effect=URLError('down')):
        assert main([]) == 1


def test_not_ready():
    err = HTTPError('http://localhost/ready',503,'down',{},BytesIO(json.dumps({'detail':{'checks':{'jobs_db':True,'worker':False}}}).encode()))
    with patch('deploy.verify_compose.urlopen', side_effect=[FakeResponse({'status':'ok'}),err]):
        result=inspect('http://localhost')
        assert result['/ready']['status'] == 503
        assert result['/ready']['checks']['worker'] is False


def test_default_url_is_the_web_service_on_loopback():
    with patch('deploy.verify_compose.urlopen', side_effect=URLError('down')) as opened:
        main([])
    assert opened.call_args_list[0].args[0] == 'http://127.0.0.1:8080/health'
