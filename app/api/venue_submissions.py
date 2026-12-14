from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_moderator, get_current_player
from app.core.security import utcnow
from app.db.session import get_session
from app.domain.enums import SubmissionStatus
from app.models import City, Sport, User, VenueSubmission
from app.schemas import VenueSubmissionIn, VenueSubmissionRead

router = APIRouter(tags=["venue moderation"])


@router.post("/venue-submissions", response_model=VenueSubmissionRead, status_code=status.HTTP_201_CREATED)
async def submit_venue(payload: VenueSubmissionIn, user: User = Depends(get_current_player),
                       session: AsyncSession = Depends(get_session)):
    if await session.get(City, payload.city_id) is None:
        raise HTTPException(status_code=422, detail="unknown city id")
    sports = set(await session.scalars(select(Sport.id).where(Sport.id.in_(payload.sport_ids))))
    if sports != set(payload.sport_ids):
        raise HTTPException(status_code=422, detail="unknown sport id")
    submission = VenueSubmission(submitted_by_id=user.id, **payload.model_dump(exclude={"is_public"}))
    session.add(submission)
    await session.commit()
    await session.refresh(submission)
    return VenueSubmissionRead.model_validate(submission)


@router.get("/venue-submissions", response_model=list[VenueSubmissionRead])
async def my_submissions(user: User = Depends(get_current_player), session: AsyncSession = Depends(get_session)):
    rows = await session.scalars(select(VenueSubmission).where(VenueSubmission.submitted_by_id == user.id)
                                 .order_by(VenueSubmission.created_at.desc(), VenueSubmission.id))
    return [VenueSubmissionRead.model_validate(row) for row in rows]


@router.get("/moderator/venue-submissions", response_model=list[VenueSubmissionRead])
async def pending_submissions(user: User = Depends(get_current_moderator), session: AsyncSession = Depends(get_session)):
    rows = await session.scalars(select(VenueSubmission).where(VenueSubmission.status == SubmissionStatus.pending)
                                 .order_by(VenueSubmission.created_at, VenueSubmission.id))
    return [VenueSubmissionRead.model_validate(row) for row in rows]


async def review_submission(submission_id: UUID, decision: SubmissionStatus, user: User, session: AsyncSession):
    submission = await session.scalar(select(VenueSubmission).where(VenueSubmission.id == submission_id).with_for_update())
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.status != SubmissionStatus.pending:
        raise HTTPException(status_code=409, detail="submission already reviewed")
    submission.status = decision
    submission.reviewed_by_id = user.id
    submission.reviewed_at = utcnow()
    await session.commit()
    return VenueSubmissionRead.model_validate(submission)


@router.post("/moderator/venue-submissions/{submission_id}/approve", response_model=VenueSubmissionRead)
async def approve_submission(submission_id: UUID, user: User = Depends(get_current_moderator),
                             session: AsyncSession = Depends(get_session)):
    return await review_submission(submission_id, SubmissionStatus.approved, user, session)


@router.post("/moderator/venue-submissions/{submission_id}/reject", response_model=VenueSubmissionRead)
async def reject_submission(submission_id: UUID, user: User = Depends(get_current_moderator),
                            session: AsyncSession = Depends(get_session)):
    return await review_submission(submission_id, SubmissionStatus.rejected, user, session)
