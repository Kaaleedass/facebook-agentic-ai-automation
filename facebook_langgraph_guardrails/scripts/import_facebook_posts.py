"""Import existing Page posts and embeddings into the live RAG table."""
import os, requests
from openai import OpenAI
from services.vector_store import connect_db
from config import EMBEDDING_MODEL, EMBEDDING_DIMENSIONS

def main(limit=100):
    page=os.getenv('FACEBOOK_PAGE_ID'); token=os.getenv('FACEBOOK_PAGE_ACCESS_TOKEN')
    if not page or not token: raise RuntimeError('Set Facebook Page credentials first')
    url=f"https://graph.facebook.com/{os.getenv('FACEBOOK_API_VERSION','v26.0')}/{page}/posts"
    params={'fields':'id,message,created_time,permalink_url','limit':min(limit,100),'access_token':token}; posts=[]
    while url and len(posts)<limit:
        r=requests.get(url,params=params,timeout=30); data=r.json()
        if not r.ok or 'error' in data: raise RuntimeError(data.get('error',{}).get('message',r.text))
        posts += [p for p in data.get('data',[]) if p.get('message','').strip()]
        url=data.get('paging',{}).get('next'); params=None
    posts=posts[:limit]
    if not posts: print('No text posts found'); return
    client=OpenAI(); saved=0
    with connect_db() as conn, conn.cursor() as cur:
        for p in posts:
            text=p['message'].strip(); emb=client.embeddings.create(model=EMBEDDING_MODEL,input=[text],dimensions=EMBEDDING_DIMENSIONS).data[0].embedding
            cur.execute('''INSERT INTO facebook_post_embeddings(facebook_post_id,page_id,post_text,created_time,permalink_url,embedding,embedding_model)
              VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(facebook_post_id) DO UPDATE SET post_text=EXCLUDED.post_text,embedding=EXCLUDED.embedding,updated_at=NOW()''',
              (p['id'],page,text,p.get('created_time'),p.get('permalink_url'),emb,EMBEDDING_MODEL)); saved+=1
    print(f'Imported/upserted {saved} posts.')
if __name__=='__main__': main()
