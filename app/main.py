import os
import json
from typing import Optional
from fastapi import FastAPI, Depends, Request, Form, File, UploadFile, Query
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from passlib.context import CryptContext
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.database import get_db
from app.services.valuation import calculate_property_score

app = FastAPI()
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SECRET_KEY", "emlakpro-izmir-gizli-anahtar-2026"))
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def get_current_user(request: Request, db: Session):
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return db.execute(
        text("SELECT id, full_name, company_name, email, role FROM users WHERE id = :id"),
        {"id": user_id}
    ).fetchone()

@app.get("/")
def home(

    request: Request,
    q: Optional[str] = Query(None),
    neighborhood_id: Optional[str] = Query(None),
    room_count: Optional[str] = Query(None),
    earthquake_regulation: Optional[str] = Query(None),
    min_price: Optional[str] = Query(None),
    max_price: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    current_user = get_current_user(request, db)
    conditions = ["p.status = 'aktif'"]
    params = {}

    if q and q.strip():
        conditions.append("(p.title ILIKE :q OR p.address_detail ILIKE :q)")
        params["q"] = f"%{q.strip()}%"

    if neighborhood_id and neighborhood_id.strip().isdigit():
        conditions.append("p.neighborhood_id = :nid")
        params["nid"] = int(neighborhood_id.strip())

    if room_count and room_count.strip():
        conditions.append("p.room_count = :room_count")
        params["room_count"] = room_count.strip()

    if earthquake_regulation and earthquake_regulation.strip():
        conditions.append("p.earthquake_regulation = :eq_reg")
        params["eq_reg"] = earthquake_regulation.strip()

    if min_price and min_price.strip():
        try:
            conditions.append("p.price >= :min_price")
            params["min_price"] = float(min_price.strip())
        except ValueError:
            pass

    if max_price and max_price.strip():
        try:
            conditions.append("p.price <= :max_price")
            params["max_price"] = float(max_price.strip())
        except ValueError:
            pass

    where_clause = " AND ".join(conditions)

    query = text(f"""
        SELECT 
            p.id, p.title, p.price, p.net_sqm, p.room_count, 
            p.earthquake_regulation, p.estimated_monthly_rent, p.address_detail,
            u.company_name,
            n.avg_sqm_price,
            ST_Y(p.location::geometry) AS lat,
            ST_X(p.location::geometry) AS lng,
            (SELECT url FROM property_media WHERE property_id = p.id AND media_type = 'photo' ORDER BY is_cover DESC, id ASC LIMIT 1) AS cover_url
        FROM properties p
        JOIN users u ON p.user_id = u.id
        LEFT JOIN neighborhoods n ON p.neighborhood_id = n.id
        WHERE {where_clause}
        ORDER BY p.created_at DESC
    """)
    rows = db.execute(query, params).fetchall()

    # Filtre menüsü için veritabanındaki mahalleleri çek
    neighborhoods = db.execute(text("""
        SELECT id, city, district, neighborhood, avg_sqm_price 
        FROM neighborhoods 
        ORDER BY district, neighborhood
    """)).fetchall()

    properties_list = []
    properties_json = []

    for r in rows:
        score = calculate_property_score(
            price=float(r.price),
            net_sqm=r.net_sqm,
            neighborhood_avg_sqm=float(r.avg_sqm_price) if r.avg_sqm_price else None,
            estimated_monthly_rent=float(r.estimated_monthly_rent) if r.estimated_monthly_rent else None
        )
        prop_dict = {
            "id": r.id,
            "title": r.title,
            "price": float(r.price),
            "net_sqm": r.net_sqm,
            "room_count": r.room_count,
            "earthquake_regulation": r.earthquake_regulation,
            "address_detail": r.address_detail,
            "company_name": r.company_name,
            "cover_url": r.cover_url,
            "score": score
        }
        properties_list.append(prop_dict)
        properties_json.append({
            "id": r.id,
            "lat": r.lat,
            "lng": r.lng,
            "title": r.title,
            "price": float(r.price),
            "score_label": score["score_label"]
        })

    poi_rows = db.execute(text("""
        SELECT name, category, ST_Y(location::geometry) AS lat, ST_X(location::geometry) AS lng 
        FROM points_of_interest
    """)).fetchall()
    
    pois_json = [{"name": p.name, "category": p.category, "lat": p.lat, "lng": p.lng} for p in poi_rows]

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "properties": properties_list,
            "properties_json": json.dumps(properties_json),
            "pois_json": json.dumps(pois_json),
            "neighborhoods": neighborhoods,
            "filters": {
                "q": q or "",
                "neighborhood_id": neighborhood_id or "",
                "room_count": room_count or "",
                "earthquake_regulation": earthquake_regulation or "",
                "min_price": min_price or "",
                "max_price": max_price or ""
            }
        }
    )
# --- ADMİN VE OFİS PANELİ ROTALARI ---

@app.get("/login")
def login_page(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse(url="/admin", status_code=303)
    return templates.TemplateResponse(request=request, name="login.html", context={"error": None})

@app.post("/login")
def login_submit(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.execute(
        text("SELECT id, full_name, company_name, email, password_hash, role FROM users WHERE email = :email"),
        {"email": email.strip().lower()}
    ).fetchone()

    if not user or not user.password_hash or not pwd_context.verify(password, user.password_hash):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "E-posta adresi veya şifre hatalı."}
        )

    request.session["user_id"] = user.id
    request.session["role"] = user.role
    return RedirectResponse(url="/admin", status_code=303)

@app.get("/register")
def register_page(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse(url="/admin", status_code=303)
    return templates.TemplateResponse(request=request, name="register.html", context={"error": None})

@app.post("/register")
def register_submit(
    request: Request,
    company_name: str = Form(...),
    full_name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db)
):
    clean_email = email.strip().lower()
    existing = db.execute(text("SELECT id FROM users WHERE email = :email"), {"email": clean_email}).fetchone()
    if existing:
        return templates.TemplateResponse(
            request=request,
            name="register.html",
            context={"error": "Bu e-posta adresi zaten kayıtlı."}
        )

    hashed_pw = pwd_context.hash(password)
    result = db.execute(text("""
        INSERT INTO users (full_name, company_name, email, password_hash, role)
        VALUES (:full_name, :company_name, :email, :password_hash, 'ofis')
        RETURNING id
    """), {
        "full_name": full_name.strip(),
        "company_name": company_name.strip(),
        "email": clean_email,
        "password_hash": hashed_pw
    })
    new_user_id = result.fetchone().id
    db.commit()

    request.session["user_id"] = new_user_id
    request.session["role"] = "ofis"
    return RedirectResponse(url="/admin", status_code=303)

@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/", status_code=303)
@app.get("/admin")
def admin_panel(request: Request, db: Session = Depends(get_db)):
    rows = db.execute(text("""
        SELECT id, title, price, net_sqm, room_count, eids_tasinmaz_no, address_detail, status
        FROM properties
        ORDER BY created_at DESC
    """)).fetchall()

    return templates.TemplateResponse(
        request=request,
        name="admin.html",
        context={"all_properties": rows}
    )

@app.post("/admin/add-property")
def add_property(
    title: str = Form(...),
    price: float = Form(...),
    estimated_monthly_rent: Optional[str] = Form(None),
    gross_sqm: int = Form(...),
    net_sqm: int = Form(...),
    room_count: str = Form(...),
    building_age: int = Form(...),
    earthquake_regulation: str = Form(...),
    eids_tasinmaz_no: str = Form(...),
    address_detail: str = Form(...),
    lat: float = Form(...),
    lng: float = Form(...),
    db: Session = Depends(get_db)
):
    rent_val = float(estimated_monthly_rent) if estimated_monthly_rent and estimated_monthly_rent.strip() else None

    insert_query = text("""
        INSERT INTO properties (
            user_id, neighborhood_id, eids_tasinmaz_no, is_eids_verified,
            title, listing_type, property_type, price,
            gross_sqm, net_sqm, room_count, building_age, earthquake_regulation,
            estimated_monthly_rent, location, address_detail, status
        ) VALUES (
            2, 1, :eids, FALSE,
            :title, 'satilik', 'daire', :price,
            :gross_sqm, :net_sqm, :room_count, :building_age, :eq_reg,
            :rent, ST_SetSRID(ST_MakePoint(:lng, :lat), 4326), :address, 'onay_bekliyor'
        )
    """)
    db.execute(insert_query, {
        "eids": eids_tasinmaz_no,
        "title": title,
        "price": price,
        "gross_sqm": gross_sqm,
        "net_sqm": net_sqm,
        "room_count": room_count,
        "building_age": building_age,
        "eq_reg": earthquake_regulation,
        "rent": rent_val,
        "lng": lng,
        "lat": lat,
        "address": address_detail
    })
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)

@app.post("/admin/approve/{property_id}")
def approve_property(property_id: int, db: Session = Depends(get_db)):
    db.execute(text("""
        UPDATE properties 
        SET status = 'aktif', is_eids_verified = TRUE 
        WHERE id = :pid
    """), {"pid": property_id})
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)

@app.post("/admin/delete/{property_id}")
def delete_property(property_id: int, db: Session = Depends(get_db)):
    db.execute(text("DELETE FROM properties WHERE id = :pid"), {"pid": property_id})
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)