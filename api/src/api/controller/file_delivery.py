import asyncio
from typing import Annotated, List, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from api.util.file_delivery import resolve_file_urls

router = APIRouter(prefix="/file")


class FileUrlsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paths: Annotated[List[str], Field(max_length=50)]
    vm_name: Optional[str] = None
    work_dir: Optional[str] = None


@router.post("/urls")
async def post_file_urls(req: FileUrlsRequest, request: Request):
    """Resolve owner-scoped CDN->S3 URLs for workspace files (todo 5069)."""
    user_id = request.state.user_id
    results = await asyncio.to_thread(
        resolve_file_urls,
        user_id,
        req.paths,
        vm_name=req.vm_name,
        work_dir=req.work_dir,
    )
    return {"results": results}
