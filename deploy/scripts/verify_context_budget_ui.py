#!/usr/bin/env python3
"""Run inside the existing Open WebUI container; print only bounded test evidence.

Uses existing service credentials in memory. Does not save chats or credentials.
The synthetic prompts are generated locally, never copied from user histories.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import urllib.error
import urllib.request


def request(path, body=None, *, b1=False, timeout=1800):
    if b1:
        origin='http://control-plane:8000'
        token=Path(os.environ['B1_OPEN_WEBUI_API_KEY_FILE']).read_text().strip()
    else:
        import jwt
        origin='http://127.0.0.1:8080'
        with sqlite3.connect('file:/app/backend/data/webui.db?mode=ro',uri=True) as db:
            user_id=db.execute("select id from user where role='admin' limit 1").fetchone()[0]
        secret=Path(os.environ['B1_OPEN_WEBUI_SECRET_KEY_FILE']).read_text().strip()
        token=jwt.encode({'id':user_id,'exp':int(time.time())+3600,'iat':int(time.time())},secret,algorithm='HS256')
    req=urllib.request.Request(origin+path, data=None if body is None else json.dumps(body).encode(),
        headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    started=time.monotonic()
    try:
        response=urllib.request.urlopen(req,timeout=timeout)
    except urllib.error.HTTPError as exc:
        return exc.code,json.loads(exc.read()),time.monotonic()-started
    with response:
        if 'text/event-stream' in response.headers.get('Content-Type',''):
            chunks=[]; content=''; reasoning=0; first=None; errors=[]; tools=[]; usage=None
            for raw in response:
                line=raw.decode().strip()
                if not line.startswith('data: ') or line=='data: [DONE]': continue
                item=json.loads(line[6:]);chunks.append(1)
                if item.get('error'): errors.append(item['error'])
                for choice in item.get('choices') or []:
                    delta=choice.get('delta') or {}
                    content+=delta.get('content') or ''
                    reasoning+=len(delta.get('reasoning_content') or '')
                    tools.extend(delta.get('tool_calls') or [])
                    if first is None and (delta.get('content') or delta.get('reasoning_content')):first=time.monotonic()-started
                if item.get('usage'): usage=item['usage']
            return response.status,{'stream_chunks':len(chunks),'content':content[:500],
                'reasoning_characters':reasoning,'ttft':first,'errors':errors,'tool_deltas':len(tools),'usage':usage},time.monotonic()-started
        return response.status,json.load(response),time.monotonic()-started


async def configure():
    os.environ['WEBUI_SECRET_KEY']=Path(os.environ['B1_OPEN_WEBUI_SECRET_KEY_FILE']).read_text().strip()
    from open_webui.models.config import Config
    values={'chat.context_compaction.enable':True,'chat.context_compaction.token_threshold':45000,
            'chat.context_compaction.token_cap':48000,'chat.context_compaction.retention_percentage':40}
    # The pinned Config service writes awaitable, per-key DB upserts.
    await Config.upsert(values)
    print(json.dumps({'persisted':await Config.get_many(*values)}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['status','configure','count','overflow','stream','compact','tools','cancel'])
    p.add_argument('--model',default='qwen3.8-flash-next-quality-eval');args=p.parse_args()
    if args.mode=='configure':asyncio.run(configure());return
    if args.mode=='status':
        status,data,_=request('/api/tasks');print(json.dumps({'tasks_http':status,'tasks':data}))
        status,data,_=request('/v1/models',b1=True)
        print(json.dumps({'models_http':status,'context_contracts':[
            {'id':m['id'],'budget':m.get('b1_context_budget')} for m in data.get('data',[]) if m['id'] in
            [args.model,'deepseek-quality','laguna-s-quality']]}));return
    payload={'model':args.model,'messages':[{'role':'user','content':'Reply with the sum of 2 and 2, in one short sentence.'}],
             'b1_tools':[],'max_tokens':1024,'stream':False}
    if args.mode=='cancel':
        payload.update(stream=True,max_tokens=4096,chat_template_kwargs={'enable_thinking':False},
            messages=[{'role':'user','content':'Print the integers 1 through 10000, one per line.'}])
        token=Path(os.environ['B1_OPEN_WEBUI_API_KEY_FILE']).read_text().strip()
        req=urllib.request.Request('http://control-plane:8000/v1/chat/completions',data=json.dumps(payload).encode(),
            headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
        saw_content=False
        with urllib.request.urlopen(req,timeout=300) as response:
            for raw in response:
                if not raw.startswith(b'data: ') or raw.strip()==b'data: [DONE]':continue
                item=json.loads(raw[6:])
                if any((c.get('delta') or {}).get('content') for c in item.get('choices',[])):
                    saw_content=True;break
        print(json.dumps({'mode':'cancel','closed_after_first_content':saw_content}),flush=True)
        assert saw_content
        return
    if args.mode=='tools':
        # Exercise the existing trusted Open WebUI tool allowlist, not an
        # arbitrary function that B1 intentionally strips for this client.
        tools=[{'type':'function','function':{'name':'fetch_url','description':'Read a supplied URL. This protocol test returns prerecorded fixture content.',
            'parameters':{'type':'object','properties':{'url':{'type':'string'}},'required':['url']}}}]
        payload.pop('b1_tools')
        payload.update(tools=tools,max_tokens=2048,messages=[{'role':'user','content':
            'This is a tool protocol test with prerecorded responses. Fetch https://example.com/München first. Then fetch the next_url supplied by that result. After the two results, state only the project identifier and quota. Do not guess tool results.'}])
        for step in range(3):
            status,count,_=request('/v1/chat/completions',{**payload,'b1_context_check':True},b1=True)
            assert status==200
            status,data,seconds=request('/openai/chat/completions',payload)
            assert status==200, data
            choice=data['choices'][0]; message=choice['message'];calls=message.get('tool_calls') or []
            print(json.dumps({'tool_step':step,'http':status,'seconds':seconds,'counted':count['n_prompt_tokens'],
                'usage':data.get('usage'),'reasoning_characters':len(message.get('reasoning_content') or ''),
                'tool_calls':len(calls),'finish_reason':choice.get('finish_reason')}),flush=True)
            assert data['usage']['prompt_tokens']==count['n_prompt_tokens']
            if step<2:
                assert len(calls)==1
                args_value=json.loads(calls[0]['function']['arguments']);assert isinstance(args_value.get('url'),str)
                assert calls[0]['function']['name']=='fetch_url'
                payload['messages'].append(message)
                payload['messages'].append({'role':'tool','tool_call_id':calls[0]['id'],
                    'content':json.dumps({'project':'ORION-47','next_url':'https://example.com/quota'} if step==0 else {'quota':'31415 MiB'},ensure_ascii=False)})
            else:
                assert not calls and 'ORION-47' in message['content'] and '31415' in message['content']
        return
    if args.mode=='count':payload['b1_context_check']=True
    elif args.mode=='overflow':
        payload['messages'][0]['content']='token '*78000
        status,data,seconds=request('/v1/chat/completions',{**payload,'b1_context_check':True},b1=True)
        print(json.dumps({'measurement_http':status,'budget':data,'seconds':seconds}),flush=True)
        assert status==200 and data['fits'] is False
    elif args.mode=='stream':payload.update(stream=True,stream_options={'include_usage':True})
    elif args.mode=='compact':
        messages=[{'role':'system','content':'Answer accurately and concisely using the conversation facts.'},
                  {'role':'user','content':'Remember: project identifier ORION-47, approved quota 31415 MiB. Keep these facts for the final question.'},
                  {'role':'assistant','content':'Noted: ORION-47, quota 31415 MiB.'}]
        for turn in range(6):
            notes='\n'.join(f'Module m{turn}_{i}: timeout={10+i%19}s; retry={i%4}; checksum={hashlib.sha256(f"{turn}/{i}".encode()).hexdigest()[:12]}.' for i in range(35))
            messages += [{'role':'user','content':'Archive these completed module observations for reference:\n'+notes},
                         {'role':'assistant','content':'Reviewed this batch. The project identifier and quota remain unchanged. No open actions.'}]
        messages += [{'role':'user','content':'What are the project identifier and approved quota from the start of our conversation? Give only those two facts.'}]
        payload.update(messages=messages,max_tokens=60000)
        status,data,seconds=request('/v1/chat/completions',{**payload,'b1_context_check':True},b1=True)
        print(json.dumps({'before_http':status,'before_budget':data,'seconds':seconds}),flush=True)
        assert status==200 and data['needs_compaction']
    ui=args.mode in ('stream','compact')
    status,data,seconds=request('/openai/chat/completions' if ui else '/v1/chat/completions',payload,b1=not ui)
    if isinstance(data,dict) and 'choices' in data:
        choice=(data.get('choices') or [{}])[0];message=choice.get('message') or {}
        data={'usage':data.get('usage'),'finish_reason':choice.get('finish_reason'),
              'content':(message.get('content') or '')[:500],'reasoning_characters':len(message.get('reasoning_content') or '')}
    print(json.dumps({'mode':args.mode,'http':status,'seconds':seconds,'result':data}),flush=True)
    assert status==(400 if args.mode=='overflow' else 200)
    if args.mode=='compact':assert 'ORION-47' in data['content'] and '31415' in data['content']


if __name__=='__main__':main()
