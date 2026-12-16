import uuid
from typing import Optional, Any, List
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status, Request
from sqlalchemy import select, desc, delete
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, ConfigDict
from datetime import datetime

from whatsapp_agent.database.session import get_db_session
from whatsapp_agent.database.models.users import User
from whatsapp_agent.database.models.workspaces import WorkspaceMember
from whatsapp_agent.database.models.knowledge import KnowledgeSource
from whatsapp_agent.security.dependencies import get_current_user, get_default_workspace_member
from whatsapp_agent.services.knowledge_service import KnowledgeService

# Create the router for Knowledge API
router = APIRouter(prefix="/knowledge", tags=["knowledge"])

# --- Schemas ---
class KnowledgeSourceResponse(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    title: str
    source_type: str
    status: str
    document_count: int
    chunk_count: int
    created_at: datetime
    
    model_config = ConfigDict(from_attributes=True)

class UrlUploadRequest(BaseModel):
    url: str
    title: Optional[str] = None

# --- Endpoints ---

@router.post("/url", response_model=KnowledgeSourceResponse, status_code=status.HTTP_201_CREATED)
async def submit_website_url(
    request: UrlUploadRequest,
    req: Request,
    workspace_member: WorkspaceMember = Depends(get_default_workspace_member),
    db: AsyncSession = Depends(get_db_session)
) -> Any:
    """Submit a website URL to be ingested as a knowledge source."""
    service = KnowledgeService(db, req.app.state.redis_pool)
    return await service.ingest_url(
        url=request.url,
        title=request.title,
        workspace_id=workspace_member.workspace_id
    )

@router.post("/document", response_model=KnowledgeSourceResponse, status_code=status.HTTP_201_CREATED)
@router.post("/upload", response_model=KnowledgeSourceResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    req: Request,
    file: UploadFile = File(...),
    title: Optional[str] = Form(None),
    workspace_member: WorkspaceMember = Depends(get_default_workspace_member),
    db: AsyncSession = Depends(get_db_session)
) -> Any:
    """Upload a PDF or Text document to be ingested as a knowledge source."""
    service = KnowledgeService(db, req.app.state.redis_pool)
    return await service.upload_document(
        file=file,
        title=title,
        workspace_id=workspace_member.workspace_id
    )

@router.get("/sources", response_model=List[KnowledgeSourceResponse])
async def list_knowledge_sources(
    workspace_member: WorkspaceMember = Depends(get_default_workspace_member),
    db: AsyncSession = Depends(get_db_session)
):
    """List all knowledge sources for the current workspace."""
    stmt = (
        select(KnowledgeSource)
        .where(KnowledgeSource.workspace_id == workspace_member.workspace_id)
        .order_by(desc(KnowledgeSource.created_at))
    )
    result = await db.execute(stmt)
    return result.scalars().all()

@router.delete("/sources/{source_id}")
async def delete_knowledge_source(
    source_id: uuid.UUID,
    workspace_member: WorkspaceMember = Depends(get_default_workspace_member),
    db: AsyncSession = Depends(get_db_session)
):
    """Delete a knowledge source and associated chunks."""
    from whatsapp_agent.database.models.knowledge import DocumentChunk
    
    await db.execute(
        delete(DocumentChunk).where(
            DocumentChunk.source_id == source_id,
            DocumentChunk.workspace_id == workspace_member.workspace_id,
        )
    )
    await db.execute(
        delete(KnowledgeSource)
        .where(KnowledgeSource.id == source_id, KnowledgeSource.workspace_id == workspace_member.workspace_id)
    )
    await db.commit()
    return {"status": "deleted"}

@router.get("/{source_id}", response_model=KnowledgeSourceResponse)
async def get_knowledge_source_status(
    source_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session)
) -> Any:
    """Check the processing status of a knowledge source."""
    # We could also restrict this by workspace_member, but keeping as is for scope
    stmt = select(KnowledgeSource).where(KnowledgeSource.id == source_id)
    result = await db.execute(stmt)
    source = result.scalars().first()
    if not source:
        raise HTTPException(status_code=404, detail="Knowledge source not found")
    return source
