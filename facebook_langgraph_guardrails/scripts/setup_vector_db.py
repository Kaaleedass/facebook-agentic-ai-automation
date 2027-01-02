from services.vector_store import ensure_schema
if __name__=='__main__':
    ensure_schema(); print('pgvector schema is ready.')
