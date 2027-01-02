import os, threading, uuid, time, secrets, hashlib, smtplib, ssl, json, random, io
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from email.message import EmailMessage
import requests
import re
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, session, redirect, url_for, g, send_file
from app_state import RUNS, RUNS_LOCK
from graph.workflow import facebook_graph
from safety.guards import check_generated_output, detect_and_mask_pii, get_openai_client
from safety.injection import detect_prompt_injection
from safety.injection import detect_prompt_injection
from monitoring.logger import log_event
from services.vector_store import save_published_post
from services.meta_ads import create_paused_page_engagement_ad, MetaAdsError
from services.persistence import init_store, audit, add_conversation, save_session_summary, get_session_summary, reserve_publish, finish_publish, get_audit_events, get_persistent_memories, set_persistent_memory, record_api_usage, get_monthly_usage
from werkzeug.security import check_password_hash
from functools import wraps
from pathlib import Path
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address


load_dotenv()
app=Flask(__name__)
app.secret_key=os.getenv('FLASK_SECRET_KEY') or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',SESSION_COOKIE_SECURE=os.getenv('COOKIE_SECURE','false').lower()=='true',MAX_CONTENT_LENGTH=25*1024*1024)
init_store()
limiter=Limiter(get_remote_address,app=app,default_limits=[os.getenv('RATE_LIMIT_DEFAULT','60 per minute')],storage_uri=os.getenv('RATELIMIT_STORAGE_URI','memory://'))

def login_required(fn):
    @wraps(fn)
    def wrapped(*args,**kwargs):
        if not session.get('user_id'): return (jsonify(error='Authentication required'),401) if request.path.startswith('/api/') else redirect(url_for('login'))
        return fn(*args,**kwargs)
    return wrapped

def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        @login_required
        def wrapped(*args,**kwargs):
            if session.get('role') not in roles: return jsonify(error='Insufficient role'),403
            return fn(*args,**kwargs)
        return wrapped
    return deco

@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options','nosniff')
    response.headers.setdefault('X-Frame-Options','DENY')
    response.headers.setdefault('Referrer-Policy','strict-origin-when-cross-origin')
    if request.path.startswith('/email-approval/'):
        response.headers['Cache-Control']='no-store'
        response.headers['Referrer-Policy']='no-referrer'
    return response

@app.before_request
def csrf_protect():
    if request.method in ('POST','PUT','PATCH','DELETE') and request.endpoint not in ('login',):
        token=session.get('csrf_token')
        supplied=request.headers.get('X-CSRF-Token') or request.form.get('csrf')
        # Email approvals use an unguessable, single-use bearer token instead of a logged-in session.
        if request.endpoint != 'email_approval_action' and (not token or supplied != token): return jsonify(error='CSRF validation failed'),400

@app.context_processor
def inject_csrf():
    if 'csrf_token' not in session: session['csrf_token']=secrets.token_urlsafe(32)
    return {'csrf_token':session['csrf_token']}

@app.get('/login')
def login(): return render_template('login.html')
@app.post('/login')
@limiter.limit('5 per minute')
def login_post():
    body=request.form
    username=os.getenv('ADMIN_USERNAME','admin'); password=os.getenv('ADMIN_PASSWORD','')
    configured_hash=os.getenv('ADMIN_PASSWORD_HASH','')
    supplied=body.get('password','')
    valid=(body.get('username','')==username and ((bool(configured_hash) and check_password_hash(configured_hash,supplied)) or (not configured_hash and bool(password) and secrets.compare_digest(password,supplied))))
    if not valid: return render_template('login.html',error='Invalid credentials'),401
    session.clear(); session['user_id']=username; session['role']=os.getenv('ADMIN_ROLE','admin'); session['csrf_token']=secrets.token_urlsafe(32)
    audit(username,None,'login')
    return redirect(url_for('home'))
@app.post('/logout')
@login_required
def logout(): audit(session['user_id'],None,'logout'); session.clear(); return redirect(url_for('login'))
def utc_now(): return datetime.now(timezone.utc).isoformat()
SCHEDULE_KEY='auto_post_schedule'
SCHEDULE_OWNER=os.getenv('ADMIN_USERNAME','admin')
SCHEDULE_LOCK=threading.RLock()
SCHEDULE_TOPICS=(
    'How Agentic AI Agents Plan Tasks and Use Tools',
    'Practical Generative AI Ideas for Everyday Work',
    'How Data Science Turns Raw Data into Better Decisions',
    'Building Reliable AI Agents with Human Oversight',
    'The Future of AI in Software Development',
    'How Retrieval-Augmented Generation Improves AI Answers',
    'Machine Learning Trends Changing Modern Technology',
    'Responsible AI: Balancing Innovation and Safety',
    'How AI Can Help Small Businesses Work Smarter',
    'Data Visualization Tips for Clearer Insights',
    'Multi-Agent AI Systems for Complex Workflows',
    'AI Automation: Useful Opportunities and Real Limits',
    'How to Evaluate the Quality of AI Generated Content',
    'The Role of Data Quality in Successful AI Projects',
    'Edge AI and the Next Generation of Smart Devices',
    'Cybersecurity Uses for Artificial Intelligence',
    'How AI Copilots Are Changing the Workplace',
    'Modern Natural Language Processing Applications',
    'AI Agents and the Importance of Guardrails',
    'Emerging Technology Trends for Data Scientists',
)
SCHEDULE_DEFAULTS={'enabled':False,'time':'09:00','posts_per_day':1,'timezone':os.getenv('APP_TIMEZONE','Asia/Kolkata'),'batch_date':None,'posts_started_today':0,'active_run_id':None,'last_run_id':None,'last_topic':None,'paused_date':None}
SCHEDULER_HEALTH={'started_at':None,'last_check_at':None,'last_error':None}
SCHEDULE_THREAD=None

def _schedule_timezone():
    try: return ZoneInfo(os.getenv('APP_TIMEZONE','Asia/Kolkata'))
    except Exception: return datetime.now().astimezone().tzinfo or timezone.utc

def _read_schedule_config():
    config=dict(SCHEDULE_DEFAULTS)
    try:
        for row in get_persistent_memories(SCHEDULE_OWNER):
            if row.get('memory_key')==SCHEDULE_KEY:
                saved=json.loads(row.get('value') or '{}')
                config.update({key:saved[key] for key in SCHEDULE_DEFAULTS if key in saved})
                break
    except Exception as exc:
        log_event('schedule_config_load_failed',error=str(exc))
    return config

SCHEDULE_CONFIG=_read_schedule_config()

def _save_schedule_config(config):
    encoded=json.dumps(config,separators=(',',':'))
    set_persistent_memory(SCHEDULE_OWNER,SCHEDULE_KEY,encoded)
    SCHEDULE_CONFIG.update(config)

def _valid_generated_image_path(image_path):
    if not image_path: return False
    try:
        base=(Path(app.root_path)/'data'/'generated_images').resolve()
        candidate=Path(image_path).resolve()
        return (base in candidate.parents and candidate.suffix.lower()=='.jpg'
                and candidate.is_file() and 0<candidate.stat().st_size<=10*1024*1024)
    except (OSError,ValueError): return False

def _approval_content_hash(draft,image_path):
    if not _valid_generated_image_path(image_path): raise ValueError('A completed generated image is required for approval.')
    digest=hashlib.sha256(); digest.update(str(draft).encode('utf-8')); digest.update(b'\0')
    with open(image_path,'rb') as image_file:
        for chunk in iter(lambda:image_file.read(65536),b''): digest.update(chunk)
    return digest.hexdigest()

def _public_run(run):
    public={key:value for key,value in run.items() if key!='image_path' and not key.endswith('_token_hash') and not key.endswith('_draft_hash')}
    if run.get('image_generation_status')=='completed' and _valid_generated_image_path(run.get('image_path')):
        public['image_url']='/api/image/'+str(run.get('id',''))
    return public

def _pause_schedule_for_run(run_id,reason):
    today=datetime.now(_schedule_timezone()).date().isoformat()
    with SCHEDULE_LOCK:
        if SCHEDULE_CONFIG.get('active_run_id')!=run_id: return
        config=dict(SCHEDULE_CONFIG); config.update(active_run_id=None,last_run_id=run_id,paused_date=today)
        try: _save_schedule_config(config)
        except Exception as exc: log_event('schedule_state_save_failed',run_id=run_id,error=str(exc))
    log_event('scheduled_posts_paused',run_id=run_id,reason=reason,date=today)

def _start_workflow_run(topic,user_id,scheduled=False,schedule_day=None,run_id=None):
    rid=run_id or str(uuid.uuid4())
    agents={k:{'name':v,'status':'queued','detail':'Waiting'} for k,v in {
      'input_guard':'Input Safety + Prompt Injection','rag_check':'Initial Topic Duplicate Check','researcher':'Researcher Agent','research_guard':'Research Output Guard','writer':'Writer Agent','article_guard':'Article Output Guard','facebook_writer':'Facebook Post Agent','draft_guard':'Final Draft Guard','evaluator':'Quality Evaluator','confidence_evaluator':'Confidence Evaluator','image_generator':'Image Generation Agent'}.items()}
    with RUNS_LOCK:
        RUNS[rid]={'id':rid,'topic':topic,'status':'running','research':'','article':'','draft':'','image_path':None,'image_model':None,'image_latency_ms':None,'image_generation_status':'pending','publish_blocked':False,'blocked_reason':'','guardrail_status':'PENDING','moderation_flagged':False,'pii_detected':False,'pii_entities':[],'published':False,'publishing':False,'auto_approved':False,'human_approval_required':False,'email_approval_status':None,'email_approval_token_hash':None,'email_approval_used_token_hash':None,'email_approval_expires_at':None,'email_approval_draft_hash':None,'confidence_score':None,'confidence':None,'post_id':None,'duplicate':None,'error':None,'created_at':utc_now(),'updated_at':utc_now(),'agents':agents,'user_id':user_id,'scheduled':scheduled,'schedule_day':schedule_day,'metrics':{'input_tokens':0,'output_tokens':0,'total_tokens':0,'cost_usd':0.0,'api_calls':0,'api_latency_ms':0.0,'agents':[]}}
    audit(user_id,rid,'workflow_started',topic_length=len(topic),scheduled=scheduled)
    # Keep an active run alive during orderly server shutdown. Daemon workers
    # can be abandoned while the interpreter shuts down ThreadPoolExecutor,
    # leaving scheduled posts half-started.
    threading.Thread(target=execute_workflow,args=(rid,topic,user_id),daemon=False).start()
    return rid

def _start_scheduled_post(today):
    with SCHEDULE_LOCK:
        config=dict(SCHEDULE_CONFIG)
        if not config.get('enabled') or config.get('active_run_id') or config.get('paused_date')==today: return None
        if config.get('batch_date')!=today:
            config.update(batch_date=today,posts_started_today=0,paused_date=None)
        if int(config.get('posts_started_today') or 0)>=int(config.get('posts_per_day') or 1): return None
        rid=str(uuid.uuid4())
        candidates=[candidate for candidate in SCHEDULE_TOPICS if candidate!=config.get('last_topic')]
        topic=random.choice(candidates or SCHEDULE_TOPICS)
        config.update(active_run_id=rid,last_run_id=rid,last_topic=topic,posts_started_today=int(config.get('posts_started_today') or 0)+1)
        try: _save_schedule_config(config)
        except Exception as exc:
            log_event('schedule_state_save_failed',error=str(exc)); return None
    try: _start_workflow_run(topic,SCHEDULE_OWNER,scheduled=True,schedule_day=today,run_id=rid)
    except Exception as exc:
        _pause_schedule_for_run(rid,str(exc))
        log_event('scheduled_workflow_start_failed',run_id=rid,error=str(exc))
        return None
    log_event('scheduled_workflow_started',run_id=rid,topic=topic,date=today,started_at=datetime.now(_schedule_timezone()).isoformat(timespec='seconds'),scheduled_time=config.get('time'),timezone=config.get('timezone'))
    return rid

def _advance_schedule_after_publish(run_id):
    today=datetime.now(_schedule_timezone()).date().isoformat()
    with SCHEDULE_LOCK:
        config=dict(SCHEDULE_CONFIG)
        if config.get('active_run_id')!=run_id: return
        config.update(active_run_id=None,last_run_id=run_id)
        can_continue=(config.get('enabled') and config.get('batch_date')==today and config.get('paused_date')!=today and int(config.get('posts_started_today') or 0)<int(config.get('posts_per_day') or 1))
        try: _save_schedule_config(config)
        except Exception as exc:
            log_event('schedule_state_save_failed',run_id=run_id,error=str(exc)); return
    if can_continue: _start_scheduled_post(today)

def _schedule_loop():
    while True:
        try:
            now=datetime.now(_schedule_timezone())
            today=now.date().isoformat()
            with SCHEDULE_LOCK:
                config=dict(SCHEDULE_CONFIG)
                SCHEDULER_HEALTH.update(last_check_at=now.isoformat(timespec='seconds'),last_error=None)
            if config.get('enabled') and not config.get('active_run_id') and config.get('paused_date')!=today:
                try: target=datetime.strptime(str(config.get('time','09:00')),'%H:%M').time()
                except ValueError: target=datetime.strptime('09:00','%H:%M').time()
                if now.time()>=target and (config.get('batch_date')!=today or int(config.get('posts_started_today') or 0)<int(config.get('posts_per_day') or 1)):
                    _start_scheduled_post(today)
        except Exception as exc:
            with SCHEDULE_LOCK:
                SCHEDULER_HEALTH['last_error']=type(exc).__name__
            log_event('schedule_loop_error',error=str(exc))
        time.sleep(5)

def _scheduler_status():
    now=datetime.now(_schedule_timezone())
    with SCHEDULE_LOCK:
        config=dict(SCHEDULE_CONFIG)
        health=dict(SCHEDULER_HEALTH)
        thread=SCHEDULE_THREAD
    next_run=None
    blocked_by=None
    due=False
    if config.get('enabled'):
        if config.get('active_run_id'):
            blocked_by='active_run'
        else:
            try: target_time=datetime.strptime(str(config.get('time','09:00')),'%H:%M').time()
            except ValueError: target_time=datetime.strptime('09:00','%H:%M').time()
            today=now.date().isoformat()
            paused=config.get('paused_date')==today
            limit_reached=config.get('batch_date')==today and int(config.get('posts_started_today') or 0)>=int(config.get('posts_per_day') or 1)
            if paused or limit_reached:
                next_day=now.date()+timedelta(days=1)
                next_run=datetime.combine(next_day,target_time,tzinfo=now.tzinfo)
                blocked_by='paused_today' if paused else 'daily_limit_reached'
            else:
                target=datetime.combine(now.date(),target_time,tzinfo=now.tzinfo)
                next_run=max(now,target)
                due=now>=target
    return {'running':bool(thread and thread.is_alive()),'server_time':now.strftime('%Y-%m-%d %H:%M:%S %Z'),'server_date':now.date().isoformat(),'last_check_at':health.get('last_check_at'),'last_error':health.get('last_error'),'check_interval_seconds':5,'next_run_at':next_run.isoformat(timespec='seconds') if next_run else None,'due':due,'blocked_by':blocked_by}

def _recover_interrupted_schedule():
    if SCHEDULE_CONFIG.get('active_run_id'):
        today=datetime.now(_schedule_timezone()).date().isoformat()
        with SCHEDULE_LOCK:
            config=dict(SCHEDULE_CONFIG); rid=config.get('active_run_id')
            # The in-memory run cache cannot survive an app restart. Clear the
            # orphaned run and return today's slot so the scheduler can retry.
            started=int(config.get('posts_started_today') or 0)
            if config.get('batch_date')==today and started>0:
                started-=1
            config.update(active_run_id=None,posts_started_today=started,paused_date=None)
            try: _save_schedule_config(config)
            except Exception as exc: log_event('schedule_recovery_save_failed',error=str(exc))
        log_event('scheduled_workflow_recovered_after_restart',run_id=rid,date=today)

_recover_interrupted_schedule()
EMAIL_APPROVAL_RECIPIENT = 'krish.paavai@gmail.com'

def send_email_approval_message(approval_url, topic, draft, expires_at):
    host=os.getenv('SMTP_HOST','').strip()
    username=os.getenv('SMTP_USERNAME','').strip()
    password=os.getenv('SMTP_PASSWORD','')
    sender=os.getenv('SMTP_FROM_EMAIL','').strip() or username
    if not host or not sender:
        raise RuntimeError('Configure SMTP_HOST and SMTP_FROM_EMAIL (or SMTP_USERNAME) in .env to send approval emails.')
    use_ssl=os.getenv('SMTP_USE_SSL','false').lower()=='true'
    use_tls=os.getenv('SMTP_USE_TLS','true').lower()=='true'
    port=int(os.getenv('SMTP_PORT','465' if use_ssl else '587'))
    if bool(username) != bool(password):
        raise RuntimeError('Set both SMTP_USERNAME and SMTP_PASSWORD, or leave both empty for an unauthenticated SMTP relay.')
    clean_topic=' '.join(str(topic or 'Facebook post').split())[:120]
    message=EmailMessage()
    message['Subject']=f'Approval required: {clean_topic}'
    message['From']=sender
    message['To']=EMAIL_APPROVAL_RECIPIENT
    message.set_content(
        'A Facebook post is waiting for your approval.\n\n'
        f'Topic: {topic}\n\n'
        'Draft to be published:\n'
        f'{draft}\n\n'
        'The approval page includes the generated image preview. Review the caption and image together.\n\n'
        'Choose Normal Facebook Page Post to use the existing publishing flow, or Facebook Ads to create a paused campaign.\n'
        'Review and choose your route here:\n'
        f'{approval_url}\n\n'
        f'This approval link expires at {expires_at} UTC.'
    )
    server=(smtplib.SMTP_SSL(host,port,timeout=20,context=ssl.create_default_context())
            if use_ssl else smtplib.SMTP(host,port,timeout=20))
    try:
        if use_tls and not use_ssl:
            server.starttls(context=ssl.create_default_context())
        if username:
            server.login(username,password)
        server.send_message(message)
    finally:
        try: server.quit()
        except Exception: pass

def email_approval_details(rid, token, consume=False):
    supplied_hash=hashlib.sha256(token.encode('utf-8')).hexdigest()
    with RUNS_LOCK:
        run=RUNS.get(rid)
        if not run: return 'invalid',None,404
        used_hash=run.get('email_approval_used_token_hash') or ''
        if run.get('email_approval_status')=='published' and used_hash and secrets.compare_digest(used_hash,supplied_hash):
            return 'published',{'post_id':run.get('post_id'),'vector_saved':run.get('vector_saved'),'vector_save_error':run.get('vector_save_error')},200
        if run.get('email_approval_status')=='ads_created' and used_hash and secrets.compare_digest(used_hash,supplied_hash):
            return 'ads_created',run.get('ads_result') or {},200
        if run.get('email_approval_status')=='ads_failed' and used_hash and secrets.compare_digest(used_hash,supplied_hash):
            return 'ads_failed',run.get('ads_error_details') or {'error':'Meta Ads creation failed.'},502
        if run.get('email_approval_status')=='approved_publish_failed' and used_hash and secrets.compare_digest(used_hash,supplied_hash):
            return 'failed',{'error':run.get('email_approval_error') or 'Facebook publishing failed.'},502
        stored_hash=run.get('email_approval_token_hash') or ''
        if run.get('email_approval_status')=='expired' and stored_hash and secrets.compare_digest(stored_hash,supplied_hash):
            return 'expired',None,410
        if run.get('email_approval_status') not in ('pending','sending') or not stored_hash or not secrets.compare_digest(stored_hash,supplied_hash):
            return 'invalid',None,404
        expires_at=float(run.get('email_approval_expires_at') or 0)
        if time.time() >= expires_at:
            run['email_approval_status']='expired'
            return 'expired',None,410
        if run.get('status')!='completed' or run.get('published') or run.get('publishing'):
            return 'unavailable',None,409
        if run.get('publish_blocked') or run.get('pii_detected') or run.get('moderation_flagged'):
            return 'blocked',None,403
        if run.get('image_generation_status')!='completed' or not _valid_generated_image_path(run.get('image_path')):
            run['email_approval_status']='stale'; run['email_approval_token_hash']=None
            return 'stale',None,409
        draft=run.get('draft') or ''
        expected_draft_hash=run.get('email_approval_draft_hash') or ''
        if not expected_draft_hash or not secrets.compare_digest(expected_draft_hash,_approval_content_hash(draft,run.get('image_path'))):
            run['email_approval_status']='stale'; run['email_approval_token_hash']=None
            return 'stale',None,409
        expires_display=datetime.fromtimestamp(expires_at,timezone.utc).strftime('%Y-%m-%d %H:%M')
        details={'topic':run.get('topic') or '', 'draft':draft, 'expires_at':expires_display, 'image_url':f'/email-approval/{rid}/{token}/image'}
        if consume:
            run['email_approval_status']='approved'
            run['email_approval_used_token_hash']=stored_hash
            run['email_approval_token_hash']=None
            run['human_approval_required']=False
            run['approval_method']='email'
        return 'review',details,200

def send_run_email_approval(rid,actor_id=None):
    base_url=os.getenv('EMAIL_APPROVAL_BASE_URL','').strip().rstrip('/')
    if not base_url.startswith(('https://','http://')):
        error='Set EMAIL_APPROVAL_BASE_URL to an app URL the approver can open.'
        with RUNS_LOCK:
            if rid in RUNS: RUNS[rid].update(email_approval_status='failed',email_approval_token_hash=None,email_approval_error=error)
        return {'error':error},503
    with RUNS_LOCK:
        run=RUNS.get(rid)
        if not run: return {'error':'Run not found'},404
        if run.get('status')!='completed' or not run.get('draft'): return {'error':'Draft is not ready'},409
        if run.get('image_generation_status')!='completed' or not _valid_generated_image_path(run.get('image_path')): return {'error':'Generated image is not ready; the post cannot proceed.'},409
        if not run.get('human_approval_required'): return {'error':'This draft is not waiting for human review.'},409
        if run.get('publish_blocked') or run.get('pii_detected') or run.get('moderation_flagged'): return {'error':'Safety checks blocked publishing'},403
        if run.get('published') or run.get('publishing'): return {'error':'Already published or publishing'},409
        try: ttl_hours=max(1.0,min(float(os.getenv('EMAIL_APPROVAL_TTL_HOURS','24')),168.0))
        except (TypeError,ValueError): ttl_hours=24.0
        token=secrets.token_urlsafe(32)
        token_hash=hashlib.sha256(token.encode('utf-8')).hexdigest()
        expires_at=time.time()+ttl_hours*3600
        draft=run['draft']; topic=run.get('topic') or ''
        owner_id=run.get('user_id')
        run.update(email_approval_status='sending',email_approval_token_hash=token_hash,email_approval_used_token_hash=None,
                   email_approval_expires_at=expires_at,email_approval_draft_hash=_approval_content_hash(draft,run.get('image_path')),
                   email_approval_recipient=EMAIL_APPROVAL_RECIPIENT,email_approval_error=None)
    approval_url=base_url+f'/email-approval/{rid}/{token}'
    expires_display=datetime.fromtimestamp(expires_at,timezone.utc).strftime('%Y-%m-%d %H:%M')
    try:
        send_email_approval_message(approval_url,topic,draft,expires_display)
    except Exception as exc:
        with RUNS_LOCK:
            current=RUNS.get(rid)
            if current and current.get('email_approval_token_hash')==token_hash:
                current.update(email_approval_status='failed',email_approval_token_hash=None,email_approval_error=str(exc))
        log_event('email_approval_send_failed',run_id=rid,error=str(exc))
        return {'error':f'Could not send approval email: {exc}'},503
    with RUNS_LOCK:
        current=RUNS.get(rid)
        if current and current.get('email_approval_token_hash')==token_hash and current.get('email_approval_status')=='sending':
            current['email_approval_status']='pending'
    audit(actor_id or owner_id,rid,'email_approval_requested',recipient=EMAIL_APPROVAL_RECIPIENT,expires_at=expires_display+' UTC')
    log_event('email_approval_sent',run_id=rid,recipient=EMAIL_APPROVAL_RECIPIENT)
    return {'ok':True,'recipient':EMAIL_APPROVAL_RECIPIENT,'expires_at':expires_display+' UTC'},200

def execute_workflow(run_id,topic,user_id):
    started=time.perf_counter()
    try:
        # This local preflight runs before LangGraph/LangSmith sees the prompt.
        # PII-bearing prompts stop here, before moderation, embeddings or any LLM.
        with RUNS_LOCK:
            RUNS[run_id]['agents']['input_guard'].update(status='running',detail='Local PII scan before any AI calls')
        input_pii=detect_and_mask_pii(topic)
        if input_pii['pii_detected']:
            entities=input_pii['pii_entities']
            entity_text=', '.join(entities) or 'personal information'
            duration=round((time.perf_counter()-started)*1000,2)
            with RUNS_LOCK:
                run=RUNS[run_id]
                run.update(status='blocked',sanitized_topic=input_pii['sanitized_text'],pii_detected=True,
                           pii_entities=entities,publish_blocked=True,
                           blocked_reason=f'Personal information was detected in the prompt ({entity_text}). Remove it and try again; no AI generation model was called.',
                           guardrail_status='BLOCKED_INPUT_PII',workflow_duration_ms=duration,updated_at=utc_now())
                run['agents']['input_guard'].update(status='blocked',detail=f'PII detected locally before model calls ({entity_text})')
            add_conversation(user_id,run_id,'USER_SANITIZED: '+str(input_pii['sanitized_text'])[:4000])
            audit(user_id,run_id,'workflow_finished',status='blocked',duration_ms=duration,pii_entities=entities)
            log_event('workflow_blocked_input_pii',run_id=run_id,pii_entities=entities)
            if RUNS[run_id].get('scheduled'): _pause_schedule_for_run(run_id,'Personal information found in scheduled prompt')
            return
        injection=detect_prompt_injection(topic)
        if injection['flagged']:
            duration=round((time.perf_counter()-started)*1000,2)
            reason='Prompt-injection instructions were detected. Rephrase this as a normal topic; no AI model was called.'
            with RUNS_LOCK:
                run=RUNS[run_id]
                run.update(status='blocked',sanitized_topic=input_pii['sanitized_text'],publish_blocked=True,
                           blocked_reason=reason,guardrail_status='BLOCKED_PROMPT_INJECTION',
                           injection_signals=injection['signals'],workflow_duration_ms=duration,updated_at=utc_now())
                run['agents']['input_guard'].update(status='blocked',detail='Prompt override instructions detected locally before model calls')
            audit(user_id,run_id,'workflow_finished',status='blocked',duration_ms=duration,injection_signals=injection['signals'])
            log_event('workflow_blocked_prompt_injection',run_id=run_id,signals=injection['signals'])
            if RUNS[run_id].get('scheduled'): _pause_schedule_for_run(run_id,'Prompt-injection instructions found in scheduled prompt')
            return
        cfg={'run_id':run_id,'topic':input_pii['sanitized_text'],'user_id':user_id}
        prior=get_session_summary(user_id,'facebook-content')
        cfg['session_memory']=prior
        cfg['persistent_memory']=get_persistent_memories(user_id)
        # LangSmith tracing is activated by LANGSMITH_TRACING + LANGSMITH_API_KEY env vars.
        config={'configurable':{'thread_id':run_id},'run_name':'facebook_content_workflow','tags':['facebook-agent','langgraph'],'metadata':{'run_id':run_id,'user_id':user_id}}
        final=facebook_graph.invoke(cfg,config=config)
        with RUNS_LOCK:
            r=RUNS[run_id]
            if r.get('scheduled'):
                final['auto_approved']=False
                final['human_approval_required']=not bool(final.get('publish_blocked'))
            r.update({k:v for k,v in final.items() if k not in ('topic',)})
            r['langgraph_thread_id']=run_id
            r['status']='blocked' if final.get('publish_blocked') else 'completed'
            r['workflow_duration_ms']=round((time.perf_counter()-started)*1000,2); r['updated_at']=utc_now()
            if final.get('human_approval_required') and r['status']=='completed': r['email_approval_status']='sending'
            if final.get('duplicate'): r['duplicate']=final['duplicate']
        # Store only sanitized input and generated output; never persist raw prompt PII.
        add_conversation(user_id,run_id,'USER_SANITIZED: '+str(final.get('sanitized_topic',''))[:4000])
        add_conversation(user_id,run_id,'ASSISTANT: '+str(final.get('draft',''))[:4000])
        save_session_summary(user_id,'facebook-content',f"Last sanitized request: {str(final.get('sanitized_topic',''))[:500]}\nLast status: {RUNS[run_id]['status']}")
        audit(user_id,run_id,'workflow_finished',status=RUNS[run_id]['status'],duration_ms=RUNS[run_id]['workflow_duration_ms'])
        log_event('workflow_finished',run_id=run_id,status=RUNS[run_id]['status'],duration_ms=RUNS[run_id]['workflow_duration_ms'])
        if final.get('human_approval_required') and RUNS[run_id].get('status')=='completed':
            result,status=send_run_email_approval(run_id,user_id)
            if status!=200: log_event('email_approval_auto_send_failed',run_id=run_id,error=result.get('error','Email approval could not be sent.'))
        if final.get('auto_approved') and os.getenv('AUTO_PUBLISH_ENABLED','false').lower() == 'true':
            auto_publish_completed_run(run_id, user_id)
        elif RUNS.get(run_id,{}).get('scheduled') and RUNS.get(run_id,{}).get('status') in ('blocked','failed'):
            _pause_schedule_for_run(run_id,RUNS[run_id].get('blocked_reason') or RUNS[run_id].get('error') or 'Safety or workflow failure')
    except Exception as exc:
        with RUNS_LOCK:
            RUNS[run_id].update(status='failed',error=f'{type(exc).__name__}: {exc}',workflow_duration_ms=round((time.perf_counter()-started)*1000,2),updated_at=utc_now())
            if RUNS[run_id]['agents']['input_guard'].get('status')=='running':
                RUNS[run_id]['agents']['input_guard'].update(status='failed',detail='Input safety scan failed closed; no publishing is allowed.')
        log_event('workflow_error',run_id=run_id,error=str(exc))
        if RUNS.get(run_id,{}).get('scheduled'): _pause_schedule_for_run(run_id,str(exc))

def publish_to_facebook(text,image_path):
    page=os.getenv('FACEBOOK_PAGE_ID'); token=os.getenv('FACEBOOK_PAGE_ACCESS_TOKEN')
    if not page or not token: raise RuntimeError('FACEBOOK_PAGE_ID or FACEBOOK_PAGE_ACCESS_TOKEN is missing')
    if not _valid_generated_image_path(image_path): raise RuntimeError('Generated image is missing or invalid')
    api=f"https://graph.facebook.com/{os.getenv('FACEBOOK_API_VERSION','v26.0')}"
    photo_url=f"{api}/{page}/photos"
    started=time.perf_counter()
    with open(image_path,'rb') as image_file:
        photo_response=requests.post(photo_url,data={'published':'false','access_token':token},files={'source':(Path(image_path).name,image_file,'image/jpeg')},timeout=90)
    try: photo_data=photo_response.json()
    except ValueError: photo_data={}
    if not photo_response.ok or 'error' in photo_data or not photo_data.get('id'):
        raise RuntimeError(photo_data.get('error',{}).get('message','Facebook image upload failed'))
    post_response=requests.post(f"{api}/{page}/feed",data={
        'message':text,
        'attached_media[0]':json.dumps({'media_fbid':str(photo_data['id'])}),
        'access_token':token,
    },timeout=60)
    try: post_data=post_response.json()
    except ValueError: post_data={}
    if not post_response.ok or 'error' in post_data or not post_data.get('id'):
        raise RuntimeError(post_data.get('error',{}).get('message','Facebook post publishing failed after image upload'))
    return str(post_data['id']),(time.perf_counter()-started)*1000


def auto_publish_completed_run(rid, user_id):
    """Publish only an evaluator-approved run when AUTO_PUBLISH_ENABLED=true."""
    with RUNS_LOCK:
        run=RUNS.get(rid)
        if not run or run.get('status')!='completed' or not run.get('auto_approved') or not run.get('draft'):
            return
        if run.get('publish_blocked') or run.get('pii_detected') or run.get('moderation_flagged'):
            return
        if run.get('image_generation_status')!='completed' or not _valid_generated_image_path(run.get('image_path')):
            return
        if run.get('published') or run.get('publishing'):
            return
        run['publishing']=True; draft=run['draft']; image_path=run['image_path']; topic=run.get('topic') or run.get('sanitized_topic') or ''
        idem_key=f"{rid}:{_approval_content_hash(draft,image_path)}"
        if not reserve_publish(idem_key,user_id,rid):
            run['publishing']=False; run['publish_error']='Publish operation already reserved; reconcile history.'; return
    audit(user_id,rid,'auto_approval_granted',confidence_score=run.get('confidence_score'))
    try:
        if detect_prompt_injection(draft)['flagged']:
            raise RuntimeError('Prompt injection pattern found in final draft')
        final=check_generated_output(draft)
        if final['moderation_flagged'] or final['pii_detected']:
            raise RuntimeError('Final moderation/PII check blocked automatic publishing')
        post_id,latency=publish_to_facebook(draft,image_path)
        finish_publish(idem_key,post_id,'published')
        save_error=None
        try: save_published_post(post_id,draft,topic=topic,run_id=rid)
        except Exception as exc:
            save_error=str(exc); log_event('vector_save_failed',run_id=rid,post_id=post_id,error=save_error)
        with RUNS_LOCK:
            RUNS[rid].update(published=True,publishing=False,post_id=post_id,facebook_latency_ms=round(latency,2),
                             vector_saved=not bool(save_error),vector_save_error=save_error,updated_at=utc_now())
        audit(user_id,rid,'facebook_auto_published',post_id=post_id,confidence_score=run.get('confidence_score'),latency_ms=round(latency,2))
        log_event('facebook_auto_published',run_id=rid,post_id=post_id,confidence_score=run.get('confidence_score'),latency_ms=round(latency,2))
    except Exception as exc:
        try: finish_publish(idem_key,'','failed')
        except Exception: pass
        audit(user_id,rid,'auto_publish_failed',error=str(exc))
        with RUNS_LOCK:
            RUNS[rid]['publishing']=False; RUNS[rid]['publish_error']=str(exc); RUNS[rid]['updated_at']=utc_now()

@app.get('/')
@login_required
def home(): return render_template('index.html', usd_to_inr=float(os.getenv('USD_TO_INR','86.0')))
@app.get('/api/health')
def health():
    return jsonify(openai_configured=bool(os.getenv('OPENAI_API_KEY')),facebook_configured=bool(os.getenv('FACEBOOK_PAGE_ID') and os.getenv('FACEBOOK_PAGE_ACCESS_TOKEN')),langsmith_configured=bool(os.getenv('LANGSMITH_API_KEY')),rag_enabled=os.getenv('RAG_ENABLED','true').lower()=='true',database_configured=bool(os.getenv('DATABASE_URL') or os.getenv('PGHOST')))

@app.get('/api/usage/monthly')
@login_required
def monthly_usage():
    return jsonify(months=get_monthly_usage(session['user_id']))

@app.get('/api/schedule')
@role_required('admin')
def schedule_status():
    with SCHEDULE_LOCK: config=dict(SCHEDULE_CONFIG)
    rid=config.get('active_run_id') or config.get('last_run_id')
    with RUNS_LOCK:
        scheduled_run=_public_run(RUNS[rid]) if rid in RUNS and RUNS[rid].get('user_id')==SCHEDULE_OWNER else None
    return jsonify(schedule=config,run=scheduled_run,scheduler=_scheduler_status())

@app.post('/api/schedule')
@role_required('admin')
def schedule_update():
    body=request.get_json(silent=True) or {}
    schedule_time=str(body.get('time') or '').strip()
    try: datetime.strptime(schedule_time,'%H:%M')
    except ValueError: return jsonify(error='Choose a valid 24-hour post time.'),400
    try: posts_per_day=int(body.get('posts_per_day'))
    except (TypeError,ValueError): return jsonify(error='Posts per day must be a whole number from 1 to 10.'),400
    if posts_per_day<1 or posts_per_day>10: return jsonify(error='Posts per day must be a whole number from 1 to 10.'),400
    enabled=body.get('enabled') is True
    with SCHEDULE_LOCK:
        config=dict(SCHEDULE_CONFIG)
        config.update(enabled=enabled,time=schedule_time,posts_per_day=posts_per_day,timezone=os.getenv('APP_TIMEZONE','Asia/Kolkata'))
        if enabled and config.get('paused_date'):
            if config.get('paused_date')==datetime.now(_schedule_timezone()).date().isoformat() and not config.get('active_run_id'):
                config['posts_started_today']=max(0,int(config.get('posts_started_today') or 0)-1)
            config['paused_date']=None
        try: _save_schedule_config(config)
        except Exception as exc: return jsonify(error=f'Could not save the schedule: {exc}'),503
    audit(session['user_id'],None,'auto_schedule_updated',enabled=enabled,time=schedule_time,posts_per_day=posts_per_day,timezone=config['timezone'])
    return jsonify(ok=True,schedule=config,scheduler=_scheduler_status())

@app.errorhandler(413)
def request_too_large(error):
    message='Audio recording must be 25 MB or smaller.' if request.path=='/api/transcribe' else 'Request body is too large.'
    return jsonify(error=message),413

@app.post('/api/transcribe')
@login_required
@limiter.limit('10 per minute')
def transcribe_audio():
    if not os.getenv('OPENAI_API_KEY'):
        return jsonify(error='OPENAI_API_KEY is not configured.'),503
    audio=request.files.get('audio')
    if not audio or not audio.filename:
        return jsonify(error='No microphone recording was uploaded.'),400
    extension=os.path.splitext(audio.filename)[1].lower()
    allowed_extensions={'.flac','.mp3','.mp4','.mpeg','.mpga','.m4a','.ogg','.wav','.webm'}
    if extension not in allowed_extensions:
        return jsonify(error='Unsupported recording format. Please record again.'),400
    audio_bytes=audio.read(25*1024*1024+1)
    if not audio_bytes:
        return jsonify(error='The recording was empty.'),400
    if len(audio_bytes)>25*1024*1024:
        return jsonify(error='Audio recording must be 25 MB or smaller.'),413
    mime_type=audio.mimetype if audio.mimetype.startswith('audio/') else 'audio/webm' if extension=='.webm' else 'application/octet-stream'
    filename='voice-topic'+extension
    model=os.getenv('OPENAI_TRANSCRIPTION_MODEL','whisper-1').strip() or 'whisper-1'
    started=time.perf_counter()
    duration_seconds=max(0.0,float(request.form.get('duration_seconds') or 0))
    try:
        transcription=get_openai_client().audio.transcriptions.create(
            model=model,
            file=(filename,io.BytesIO(audio_bytes),mime_type),
        )
        transcript=(transcription.text or '').strip()
        if not transcript:
            return jsonify(error='No speech was recognized. Please try again.'),422
        latency=time.perf_counter()-started
        minutes=duration_seconds/60.0
        rate=float(os.getenv('WHISPER_USD_PER_MINUTE','0.006'))
        record_api_usage(None,session['user_id'],'openai','whisper_transcription',model,0,0,minutes,'audio_minutes',minutes*rate,latency)
        return jsonify(text=transcript,model=model,latency_seconds=round(latency,3),audio_minutes=round(minutes,4))
    except Exception as exc:
        log_event('audio_transcription_failed',model=model,error_type=type(exc).__name__)
        return jsonify(error='OpenAI could not transcribe this recording. Check the API key and try again.'),502

@app.post('/api/run')
@login_required
@limiter.limit(os.getenv('RATE_LIMIT_RUN','10 per minute'))
def start_run():
    body=request.get_json(silent=True) or {}; topic=(body.get('topic') or '').strip()
    if not topic: return jsonify(error='Please enter a topic or prompt.'),400
    if len(topic)>2000: return jsonify(error='Prompt must be 2,000 characters or fewer.'),400
    rid=_start_workflow_run(topic,session['user_id'])
    return jsonify(run_id=rid),202
@app.post('/api/retry/<rid>')
@login_required
def retry_blocked_run(rid):
    with RUNS_LOCK:
        old=RUNS.get(rid)
        if not old or (old.get('user_id')!=session['user_id'] and session.get('role')!='admin'):
            return jsonify(error='Run not found'),404
        if old.get('status') not in ('blocked','failed'):
            return jsonify(error='Only blocked or failed workflows can be retried.'),409
        if old.get('retry_count',0)>=1:
            return jsonify(error='The one allowed retry has already been used.'),409
        topic=old.get('topic') or old.get('sanitized_topic') or ''
        owner=old.get('user_id')
        old['retry_count']=1
    body=request.get_json(silent=True) or {}
    topic=str(body.get('topic') or topic).strip()
    if not topic or len(topic)>2000:
        return jsonify(error='Retry topic must contain 1 to 2,000 characters.'),400
    new_id=_start_workflow_run(topic,owner)
    with RUNS_LOCK:
        RUNS[new_id]['retry_of']=rid
        RUNS[new_id]['retry_count']=1
    audit(owner,new_id,'blocked_workflow_retried',retry_of=rid)
    return jsonify(run_id=new_id,retry_count=1),202

@app.get('/api/image/<rid>')
@login_required
def run_image(rid):
    with RUNS_LOCK:
        run=RUNS.get(rid)
        if not run or (run.get('user_id')!=session['user_id'] and session.get('role')!='admin'):
            return jsonify(error='Run not found'),404
        image_path=run.get('image_path')
        ready=run.get('image_generation_status')=='completed' and _valid_generated_image_path(image_path)
    if not ready: return jsonify(error='Generated image is not available.'),404
    response=send_file(image_path,mimetype='image/jpeg',conditional=True,max_age=0)
    response.headers['Cache-Control']='private, no-store'
    return response

@app.get('/email-approval/<rid>/<token>/image')
@limiter.limit('30 per hour')
def email_approval_image(rid,token):
    state,_,status=email_approval_details(rid,token)
    if state!='review': return jsonify(error='Approval image is not available.'),status
    with RUNS_LOCK:
        run=RUNS.get(rid)
        image_path=run.get('image_path') if run else None
        ready=bool(run and run.get('image_generation_status')=='completed' and _valid_generated_image_path(image_path))
    if not ready: return jsonify(error='Approval image is not available.'),404
    response=send_file(image_path,mimetype='image/jpeg',conditional=True,max_age=0)
    response.headers['Cache-Control']='no-store'
    response.headers['Referrer-Policy']='no-referrer'
    return response

@app.get('/api/status/<rid>')
@login_required
def status(rid):
    with RUNS_LOCK:
        if rid not in RUNS or RUNS[rid].get('user_id')!=session['user_id'] and session.get('role')!='admin':return jsonify(error='Run not found'),404
        run=RUNS[rid]
        if run.get('email_approval_status')=='pending' and run.get('email_approval_expires_at') and time.time()>=run['email_approval_expires_at']:
            run['email_approval_status']='expired'
        public_run=_public_run(run)
        return jsonify(public_run)
def publish_completed_run(rid,user_id,allow_admin=False,approval_source='direct'):
    with RUNS_LOCK:
        run=RUNS.get(rid)
        if not run or (run.get('user_id')!=user_id and not allow_admin): return {'error':'Run not found'},404
        if run.get('status')!='completed' or not run.get('draft'): return {'error':'Draft is not ready'},409
        if run.get('image_generation_status')!='completed' or not _valid_generated_image_path(run.get('image_path')): return {'error':'Generated image is not ready; the post cannot proceed.'},409
        if run.get('publish_blocked') or run.get('pii_detected') or run.get('moderation_flagged'): return {'error':'Safety checks blocked publishing'},403
        if run.get('published') or run.get('publishing'): return {'error':'Already published or publishing'},409
        auto_route=bool(run.get('auto_approved'))
        scheduled_run=bool(run.get('scheduled'))
        draft=run['draft']; image_path=run['image_path']; topic=run.get('topic') or run.get('sanitized_topic') or ''
        run['publishing']=True
        idem_key=f"{rid}:{_approval_content_hash(draft,image_path)}"
        if not reserve_publish(idem_key,user_id,rid):
            run['publishing']=False
            return {'error':'This publish operation was already reserved; check audit/history before retrying.'},409
    event='approval_granted' if not auto_route else 'auto_approval_publish_requested'
    audit_details={'draft_length':len(draft),'confidence_score':run.get('confidence_score')}
    if approval_source=='email': audit_details.update(approval_method='email',approver=EMAIL_APPROVAL_RECIPIENT)
    elif not auto_route: audit_details.update(approval_method='direct')
    try:
        audit(user_id,rid,event,**audit_details)
        if detect_prompt_injection(draft)['flagged']: raise RuntimeError('Prompt injection pattern found in final draft')
        final=check_generated_output(draft)
        if final['moderation_flagged'] or final['pii_detected']: raise RuntimeError('Final moderation/PII check blocked publishing')
        post_id,latency=publish_to_facebook(draft,image_path)
        finish_publish(idem_key,post_id,'published')
        save_error=None
        try: save_published_post(post_id,draft,topic=topic,run_id=rid)
        except Exception as exc: save_error=str(exc); log_event('vector_save_failed',run_id=rid,post_id=post_id,error=save_error)
        with RUNS_LOCK:
            current=RUNS[rid]
            current.update(published=True,publishing=False,post_id=post_id,facebook_latency_ms=round(latency,2),vector_saved=not bool(save_error),vector_save_error=save_error,human_approval_required=False,approval_method=approval_source,updated_at=utc_now())
            if approval_source=='email': current['email_approval_status']='published'; current['email_approval_token_hash']=None
            elif current.get('email_approval_status') in ('sending','pending','approved'):
                current['email_approval_status']='cancelled'; current['email_approval_token_hash']=None; current['email_approval_used_token_hash']=None
        audit(user_id,rid,'facebook_published',post_id=post_id,latency_ms=round(latency,2),vector_saved=not bool(save_error),approval_method=approval_source)
        log_event('facebook_published',run_id=rid,post_id=post_id,latency_ms=round(latency,2),vector_saved=not bool(save_error),approval_method=approval_source)
        if scheduled_run: _advance_schedule_after_publish(rid)
        return {'ok':True,'post_id':post_id,'facebook_latency_ms':round(latency,2),'vector_saved':not bool(save_error),'vector_save_error':save_error},200
    except Exception as exc:
        try: finish_publish(idem_key,'','failed')
        except Exception: pass
        audit(user_id,rid,'publish_failed',error=str(exc),approval_method=approval_source)
        with RUNS_LOCK:
            RUNS[rid]['publishing']=False; RUNS[rid]['publish_error']=str(exc); RUNS[rid]['updated_at']=utc_now()
            if approval_source=='email': RUNS[rid]['email_approval_status']='approved_publish_failed'; RUNS[rid]['email_approval_error']=str(exc)
        if scheduled_run: _pause_schedule_for_run(rid,str(exc))
        return {'error':str(exc)},502

@app.post('/api/publish/<rid>')
@role_required('admin','operator')
@limiter.limit('5 per minute')
def publish(rid):
    body=request.get_json(silent=True) or {}
    with RUNS_LOCK:
        run=RUNS.get(rid)
        auto_route=bool(run and run.get('auto_approved'))
    if not auto_route and body.get('confirm') is not True: return jsonify(error='Explicit human confirmation is required for human-review drafts'),400
    result,status=publish_completed_run(rid,session['user_id'],allow_admin=session.get('role')=='admin',approval_source='direct')
    return jsonify(result),status

@app.post('/api/request-email-approval/<rid>')
@role_required('admin','operator')
@limiter.limit('3 per hour')
def request_email_approval(rid):
    with RUNS_LOCK:
        run=RUNS.get(rid)
        if not run or (run.get('user_id')!=session['user_id'] and session.get('role')!='admin'): return jsonify(error='Run not found'),404
    result,status=send_run_email_approval(rid,actor_id=session['user_id'])
    return jsonify(result),status

@app.get('/email-approval/<rid>/<token>')
@limiter.limit('20 per hour')
def email_approval_review(rid,token):
    state,details,status=email_approval_details(rid,token)
    return render_template('email_approval.html',state=state,details=details or {},recipient=EMAIL_APPROVAL_RECIPIENT),status

@app.post('/email-approval/<rid>/<token>')
@limiter.limit('10 per hour')
def email_approval_action(rid,token):
    destination=(request.form.get('destination') or 'normal').strip().lower()
    if destination not in ('normal','ads'):
        return render_template('email_approval.html',state='invalid',details={},recipient=EMAIL_APPROVAL_RECIPIENT),400

    # Ads are temporarily unavailable while the Meta app is not enabled for Ads.
    # Keep the approval token untouched and require a second, explicit approval
    # for the existing Normal Facebook Page Post flow. Never create ad objects here.
    if destination == 'ads':
        review_state, review_details, review_status = email_approval_details(rid, token, consume=False)
        if review_state != 'review':
            return render_template('email_approval.html', state=review_state, details=review_details or {}, recipient=EMAIL_APPROVAL_RECIPIENT), review_status
        review_details['ads_unavailable'] = True
        return render_template('email_approval.html', state='review', details=review_details, recipient=EMAIL_APPROVAL_RECIPIENT), 200

    ads_inputs={}
    if destination=='ads':
        try:
            budget=float(request.form.get('daily_budget_inr',''))
            duration=int(request.form.get('duration_days',''))
            age_min=int(request.form.get('age_min','18'))
            age_max=int(request.form.get('age_max','65'))
            country=(request.form.get('country') or 'IN').strip().upper()
            if budget < 1 or budget > 10000000: raise ValueError('Daily budget must be between ₹1 and ₹10,000,000.')
            if not 1 <= duration <= 365: raise ValueError('Duration must be between 1 and 365 days.')
            if not 18 <= age_min <= age_max <= 65: raise ValueError('Age range must be between 18 and 65.')
            if len(country)!=2 or not country.isalpha(): raise ValueError('Select a valid country.')
            ads_inputs={'daily_budget_inr':budget,'duration_days':duration,'age_min':age_min,'age_max':age_max,'country':country}
        except (TypeError,ValueError) as exc:
            review_state, review_details, _ = email_approval_details(rid, token, consume=False)
            if review_state != 'review':
                return render_template('email_approval.html',state=review_state,details=review_details or {},recipient=EMAIL_APPROVAL_RECIPIENT),400
            review_details['error'] = str(exc)
            return render_template('email_approval.html',state='review',details=review_details,recipient=EMAIL_APPROVAL_RECIPIENT),400

    state,details,status=email_approval_details(rid,token,consume=True)
    if state!='review':
        return render_template('email_approval.html',state=state,details=details or {},recipient=EMAIL_APPROVAL_RECIPIENT),status

    with RUNS_LOCK:
        run=RUNS.get(rid)
        user_id=run.get('user_id') if run else None
        image_path=run.get('image_path') if run else None
        draft=run.get('draft') if run else ''
        if run:
            run['approval_destination']=destination

    # Keep the existing normal Facebook Page publishing path unchanged.
    result,status=publish_completed_run(rid,user_id,approval_source='email')
    if status==200:
        state='published'
        details={'post_id':result.get('post_id'),'vector_saved':result.get('vector_saved'),'vector_save_error':result.get('vector_save_error')}
    else:
        state='failed'
        details={'error':result.get('error','Facebook publishing failed.')}
        with RUNS_LOCK:
            current=RUNS.get(rid)
            if current and current.get('email_approval_status')=='approved':
                current['email_approval_status']='approved_publish_failed'; current['email_approval_error']=details['error']
    return render_template('email_approval.html',state=state,details=details,recipient=EMAIL_APPROVAL_RECIPIENT),status

@app.get('/api/history')
@login_required
def history():
    try:
        from services.vector_store import get_post_history
        return jsonify(posts=get_post_history(int(request.args.get('limit',10))))
    except Exception as exc:return jsonify(error=str(exc)),503
@app.post('/api/memory')
@role_required('admin')
def memory_write():
    body=request.get_json(silent=True) or {}; key=(body.get('key') or '').strip(); value=(body.get('value') or '').strip()
    if not key or not value or len(key)>100 or len(value)>4000: return jsonify(error='Valid key and value are required (max 100/4000 chars)'),400
    set_persistent_memory(session['user_id'],key,value); audit(session['user_id'],None,'persistent_memory_updated',key=key)
    return jsonify(ok=True)

@app.get('/api/audit')
@role_required('admin')
def audit_api(): return jsonify(events=get_audit_events(request.args.get('limit',100)))

@app.post('/api/reject/<rid>')
@role_required('admin','operator')
def reject(rid):
    with RUNS_LOCK:
        run=RUNS.get(rid)
        if not run or run.get('user_id')!=session['user_id'] and session.get('role')!='admin': return jsonify(error='Run not found'),404
        if run.get('published'): return jsonify(error='Already published'),409
        scheduled_run=bool(run.get('scheduled'))
        run['status']='rejected'; run['publish_blocked']=True; run['blocked_reason']='Rejected by human reviewer.'
    audit(session['user_id'],rid,'approval_rejected')
    if scheduled_run: _pause_schedule_for_run(rid,'Rejected by human reviewer')
    return jsonify(ok=True)

def _start_schedule_thread():
    global SCHEDULE_THREAD
    with SCHEDULE_LOCK:
        if SCHEDULE_THREAD and SCHEDULE_THREAD.is_alive(): return
        SCHEDULER_HEALTH.update(started_at=datetime.now(_schedule_timezone()).isoformat(timespec='seconds'),last_error=None)
        SCHEDULE_THREAD=threading.Thread(target=_schedule_loop,daemon=True,name='scheduled-posts')
        worker=SCHEDULE_THREAD
    worker.start()
    log_event('schedule_runner_started',timezone=os.getenv('APP_TIMEZONE','Asia/Kolkata'))

_start_schedule_thread()

if __name__=='__main__':
    #app.run(host='127.0.0.1',port=int(os.getenv('PORT','5000')),debug=False,threaded=True)
    app.run(host='0.0.0.0',port=int(os.getenv('PORT','5000')),debug=False,threaded=True)
