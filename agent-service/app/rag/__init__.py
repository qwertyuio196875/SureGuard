from langchain_ollama import OllamaEmbeddings
from langchain_milvus import Milvus, BM25BuiltInFunction
from app.core.config import settings
from app.rag.pipeline import RAGPipeline
from app.rag.retriever import ParentChunkRetriever

_embeddings: OllamaEmbeddings | None = None
_vector_store: Milvus | None = None
_rag_pipeline: RAGPipeline | None = None
_retriever: ParentChunkRetriever | None = None


def _ensure_rag() -> None:
    """首次使用时才连接 Milvus，避免导入即连、Milvus 未就绪时整个服务起不来。"""
    global _embeddings, _vector_store, _rag_pipeline, _retriever
    if _vector_store is not None:
        return
    _embeddings = OllamaEmbeddings(
        model="qwen3-embedding:0.6b",  # 性价比高的模型
        dimensions=1024,
    )
    _vector_store = Milvus(
        embedding_function=_embeddings,
        collection_name="insurance_collection",
        builtin_function=BM25BuiltInFunction(analyzer_params={"type": "chinese"}),
        vector_field=["dense", "sparse"],
        connection_args={"uri": settings.rag.milvus_url},
        auto_id=True,
    )
    _rag_pipeline = RAGPipeline(_vector_store)
    _retriever = ParentChunkRetriever(_vector_store)


def get_retriever() -> ParentChunkRetriever:
    _ensure_rag()
    return _retriever


def __getattr__(name: str):
    if name in {"embeddings", "vector_store", "rag_pipeline", "retriever"}:
        _ensure_rag()
        return {
            "embeddings": _embeddings,
            "vector_store": _vector_store,
            "rag_pipeline": _rag_pipeline,
            "retriever": _retriever,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def close_rag() -> None:
    if _vector_store is None:
        return
    _rag_pipeline.close()
    _vector_store.client.close()


__all__ = ["embeddings", "vector_store", "rag_pipeline", "retriever", "close_rag"]
