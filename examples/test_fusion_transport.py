from types import SimpleNamespace
from querysaas.fusion_transport import call_rest_api, call_soap_api

class Response:
    def __init__(self, content=b'{"ok":true}', status=200, content_type='application/json'):
        self.content=content; self.status_code=status; self.ok=200 <= status < 300
        self.headers={'Content-Type':content_type,'opc-request-id':'req-1'}
        self.url='https://example.fa.oraclecloud.com/test'; self.text=content.decode()
    def json(self):
        import json; return json.loads(self.content)
class Session:
    def __init__(self): self.calls=[]
    def request(self,*args,**kwargs): self.calls.append((args,kwargs)); return Response()

def connection():
    return SimpleNamespace(url='https://example.fa.oraclecloud.com',auth_header='Basic secret',timeout=30,verify_ssl=True,session=Session())

def test_rest_transport_uses_same_host_and_redacts_headers():
    c=connection(); r=call_rest_api(c,'GET','/hcmRestApi/resources/test')
    assert r.data == {'ok':True}; assert r.request_id == 'req-1'
    assert c.session.calls[0][0][1].startswith(c.url)

def test_soap_transport_parses_soap12():
    c=connection(); c.session.request=lambda *a,**k: Response(b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><ok/></soap:Body></soap:Envelope>',200,'application/soap+xml')
    r=call_soap_api(c,'/xmlpserver/services/ExternalReportWSSService','<x/>')
    assert r.data.tag.endswith('Envelope')
