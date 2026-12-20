from fastapi import APIRouter, UploadFile, File, Query
from dotenv import load_dotenv
from utils import database, schemas
from sqlalchemy.orm import Session
from fastapi import Depends, Form, HTTPException
from datetime import timezone
from dateutil import parser
from services.bet_service import BetService

load_dotenv()

router = APIRouter(prefix="/bets", tags=["Bets"])

@router.get("/get-tickets")
def read_betting_tickets(
    page:   int = Query(0,  ge=0),
    limit:  int = Query(10, ge=1, le=100),
    search: str = Query(''),
    league: str = Query(''),
    date:   str = Query(None, description="YYYY-MM-DD, filters by match_datetime's calendar day"),
    db: Session = Depends(database.get_db),
):
  return BetService(db).get_tickets_paginated(page=page, limit=limit, search=search, league=league, date=date)

@router.get("/stats")
def get_bets_stats(league: str = Query(''), date: str = Query(None), db: Session = Depends(database.get_db)):
  return BetService(db).get_stats(league=league, date=date)

@router.get("/analytics")
def get_bets_analytics(db: Session = Depends(database.get_db)):
  return BetService(db).get_analytics()

@router.get("/leagues")
def get_leagues_by_sport(sport: str = Query(...), db: Session = Depends(database.get_db)):
  return BetService(db).get_leagues_by_sport(sport)

@router.get("/get-ticket-by-id")
def get_ticket_by_id(ticket_id: str, db: Session = Depends(database.get_db)):
  bet_service = BetService(db)
  return bet_service.get_ticket_by_id(ticket_id)

@router.post("/create-ticket")
async def create_betting_ticket(ticket: schemas.BettingTicketCreate, db: Session = Depends(database.get_db)):
  """
  Create a new betting ticket.
  """
  bet_service = BetService(db)
  return bet_service.create_ticket(ticket.dict())

@router.put("/update-ticket")
def update_betting_ticket(ticket: schemas.BettingTicketCreate, db: Session = Depends(database.get_db)):
  """
  Update a betting ticket by its ID.
  """
  bet_service = BetService(db)
  return bet_service.update_ticket(ticket.ticket_id, ticket.dict())

@router.delete("/delete-ticket")
def delete_betting_ticket(ticket_id: str, db: Session = Depends(database.get_db)):
  """
  Delete a betting ticket by its ID.
  """
  bet_service = BetService(db)
  return bet_service.delete_ticket(ticket_id)

@router.post("/upload-ticket-image")
async def upload_ticket_image(ticket_id: str, file: UploadFile = File(...), db: Session = Depends(database.get_db)):
  """
  Upload an image for a betting ticket by its ID.
  """
  bet_service = BetService(db)
  success = bet_service.update_ticket_image(ticket_id, file)
  if not success:
    return {"message": "Failed to upload image"}
  return {"message": "Image uploaded successfully"}

def convert_to_utc(date_str: str):    
    dt = parser.parse(date_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)