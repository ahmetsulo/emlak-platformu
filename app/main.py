import csv
import io
import json
import os
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from passlib.context import CryptContext
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.database import get_db
from app.services.valuation import calculate_property_score

app = FastAPI(title="VENDİ Gayrimenkul Platformu")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SECRET_KEY", "emlakpro-izmir-gizli-anahtar-2026"),
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
static_dir = os.path.join(BASE_DIR, "static")
templates_dir = os.path.join(BASE_DIR, "templates")

if os.path.isdir(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

templates = Jinja2Templates(directory=templates_dir)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def get_current_user(request: Request, db: Session):
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return db.execute(
        text("SELECT id, full_name, company_name, email, role FROM users WHERE id = :id"),
        {"id": user_id},
    ).fetchone()


# --- 1. ANA KARŞILAMA EKRANI ---
@app.get("/")
def landing_page(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    return templates.TemplateResponse(
        request=request,
        name="landing.html",
        context={"current_user": current_user},
    )


# --- 2. İLANLAR SAYFASI & FİLTRELEME ---
@app.get("/ilanlar")
def listings_page(
    request: Request,
    q: Optional[str] = Query(None),
    listing_type: Optional[str] = Query(None),
    property_type: Optional[str] = Query(None),
    neighborhood_id: Optional[str] = Query(None),
    room_count: Optional[str] = Query(None),
    earthquake_regulation: Optional[str] = Query(None),
    floor_location: Optional[str] = Query(None),
    heating_type: Optional[str] = Query(None),
    has_balcony: Optional[str] = Query(None),
    min_price: Optional[str] = Query(None),
    max_price: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    conditions = ["p.status = 'aktif'"]
    params = {}

    if q and q.strip():
        conditions.append(
            "(p.title ILIKE :q OR p.address_detail ILIKE :q OR n.neighborhood ILIKE :q OR n.district ILIKE :q)"
        )
        params["q"] = f"%{q.strip()}%"

    if listing_type and listing_type.strip() in ("satilik", "kiralik"):
        conditions.append("p.listing_type = :listing_type")
        params["listing_type"] = listing_type.strip()

    if property_type and property_type.strip() in ("daire", "villa", "arsa", "is_yeri"):
        conditions.append("p.property_type = :property_type")
        params["property_type"] = property_type.strip()

    if neighborhood_id and neighborhood_id.strip().isdigit():
        conditions.append("p.neighborhood_id = :nid")
        params["nid"] = int(neighborhood_id.strip())

    if room_count and room_count.strip():
        conditions.append("p.room_count = :room_count")
        params["room_count"] = room_count.strip()

    if earthquake_regulation and earthquake_regulation.strip():
        conditions.append("p.earthquake_regulation = :eq_reg")
        params["eq_reg"] = earthquake_regulation.strip()

    if floor_location and floor_location.strip():
        conditions.append("p.floor_location ILIKE :floor_loc")
        params["floor_loc"] = f"%{floor_location.strip()}%"

    if heating_type and heating_type.strip():
        conditions.append("p.heating_type ILIKE :heating_type")
        params["heating_type"] = f"%{heating_type.strip()}%"

    if has_balcony and has_balcony.strip() in ("1", "true", "on", "evet"):
        conditions.append("p.has_balcony IS TRUE")

    if min_price and min_price.strip():
        try:
            conditions.append("p.price >= :min_price")
            params["min_price"] = float(min_price.strip().replace(",", "."))
        except ValueError:
            pass

    if max_price and max_price.strip():
        try:
            conditions.append("p.price <= :max_price")
            params["max_price"] = float(max_price.strip().replace(",", "."))
        except ValueError:
            pass

    where_clause = " AND ".join(conditions)

    query = text(f"""
        SELECT
            p.id, p.title, p.price, p.net_sqm, p.room_count,
            p.listing_type, p.property_type, p.floor_location, p.heating_type, p.has_balcony,
            p.earthquake_regulation, p.estimated_monthly_rent, p.address_detail,
            u.company_name,
            n.neighborhood AS neighborhood_name,
            n.district AS district_name,
            n.avg_sqm_price,
            ST_Y(p.location::geometry) AS lat,
            ST_X(p.location::geometry) AS lng,
            (
                SELECT url FROM property_media
                WHERE property_id = p.id AND media_type = 'photo'
                ORDER BY is_cover DESC, id ASC LIMIT 1
            ) AS cover_url
        FROM properties p
        JOIN users u ON p.user_id = u.id
        LEFT JOIN neighborhoods n ON p.neighborhood_id = n.id
        WHERE {where_clause}
        ORDER BY p.created_at DESC
    """)
    rows = db.execute(query, params).fetchall()

    neighborhoods = db.execute(
        text("""
            SELECT id, city, district, neighborhood, avg_sqm_price
            FROM neighborhoods
            ORDER BY district, neighborhood
        """)
    ).fetchall()

    properties_list = []
    properties_json = []

    for r in rows:
        score = calculate_property_score(
            price=float(r.price),
            net_sqm=r.net_sqm,
            neighborhood_avg_sqm=float(r.avg_sqm_price) if r.avg_sqm_price else None,
            estimated_monthly_rent=float(r.estimated_monthly_rent) if r.estimated_monthly_rent else None,
        )
        prop_dict = {
            "id": r.id,
            "title": r.title,
            "price": float(r.price),
            "net_sqm": r.net_sqm,
            "room_count": r.room_count,
            "listing_type": r.listing_type or "satilik",
            "property_type": r.property_type or "daire",
            "floor_location": r.floor_location,
            "heating_type": r.heating_type,
            "has_balcony": bool(r.has_balcony),
            "neighborhood_name": r.neighborhood_name,
            "district_name": r.district_name,
            "earthquake_regulation": r.earthquake_regulation,
            "address_detail": r.address_detail,
            "company_name": r.company_name,
            "cover_url": r.cover_url,
            "score": score,
        }
        properties_list.append(prop_dict)
        if r.lat is not None and r.lng is not None:
            properties_json.append(
                {
                    "id": r.id,
                    "lat": r.lat,
                    "lng": r.lng,
                    "title": r.title,
                    "price": float(r.price),
                    "score_label": score["score_label"],
                }
            )

    poi_rows = db.execute(
        text("""
            SELECT name, category, ST_Y(location::geometry) AS lat, ST_X(location::geometry) AS lng
            FROM points_of_interest
        """)
    ).fetchall()

    pois_json = [
        {"name": p.name, "category": p.category, "lat": p.lat, "lng": p.lng}
        for p in poi_rows
        if p.lat is not None and p.lng is not None
    ]

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "current_user": current_user,
            "properties": properties_list,
            "properties_json": json.dumps(properties_json),
            "pois_json": json.dumps(pois_json),
            "neighborhoods": neighborhoods,
            "filters": {
                "q": q or "",
                "listing_type": listing_type or "",
                "property_type": property_type or "",
                "neighborhood_id": neighborhood_id or "",
                "room_count": room_count or "",
                "earthquake_regulation": earthquake_regulation or "",
                "floor_location": floor_location or "",
                "heating_type": heating_type or "",
                "has_balcony": has_balcony or "",
                "min_price": min_price or "",
                "max_price": max_price or "",
            },
        },
    )


# --- 3. GİRİŞ, KAYIT VE ÇIKIŞ ---
@app.get("/login")
def login_page(request: Request):
    if request.session.get("user_id"):
        target = "/admin" if request.session.get("role") == "admin" else "/ilanlar"
        return RedirectResponse(url=target, status_code=303)
    return templates.TemplateResponse(request=request, name="login.html", context={"error": None})


@app.post("/login")
def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    clean_email = email.strip().lower()
    user = db.execute(
        text("SELECT id, full_name, company_name, email, password_hash, role FROM users WHERE LOWER(email) = :email"),
        {"email": clean_email},
    ).fetchone()

    if not user or not user.password_hash or not pwd_context.verify(password, user.password_hash):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "E-posta adresi veya şifre hatalı."},
        )

    request.session["user_id"] = user.id
    request.session["role"] = user.role
    target_url = "/admin" if user.role == "admin" else "/ilanlar"
    return RedirectResponse(url=target_url, status_code=303)


@app.get("/register")
def register_page(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse(url="/ilanlar", status_code=303)
    return templates.TemplateResponse(request=request, name="register.html", context={"error": None})


@app.post("/register")
def register_submit(
    request: Request,
    company_name: str = Form(...),
    full_name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    clean_email = email.strip().lower()
    existing = db.execute(
        text("SELECT id FROM users WHERE LOWER(email) = :email"),
        {"email": clean_email},
    ).fetchone()
    if existing:
        return templates.TemplateResponse(
            request=request,
            name="register.html",
            context={"error": "Bu e-posta adresi zaten kayıtlı."},
        )

    hashed_pw = pwd_context.hash(password)
    result = db.execute(
        text("""
            INSERT INTO users (full_name, company_name, email, password_hash, role)
            VALUES (:full_name, :company_name, :email, :password_hash, 'ofis')
            RETURNING id
        """),
        {
            "full_name": full_name.strip(),
            "company_name": company_name.strip(),
            "email": clean_email,
            "password_hash": hashed_pw,
        },
    )
    new_user_id = result.fetchone().id
    db.commit()
    request.session["user_id"] = new_user_id
    request.session["role"] = "ofis"
    return RedirectResponse(url="/ilanlar", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/", status_code=303)


# --- 4. ADMİN PANELİ VE İLAN YÖNETİMİ ---
@app.get("/admin")
def admin_panel(request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    rows = db.execute(
        text("""
            SELECT
                p.id, p.title, p.price, p.net_sqm, p.gross_sqm, p.room_count,
                p.building_age, p.earthquake_regulation, p.estimated_monthly_rent,
                p.listing_type, p.property_type, p.neighborhood_id,
                p.floor_location, p.heating_type, p.has_balcony,
                p.eids_tasinmaz_no, p.address_detail, p.status,
                ST_Y(p.location::geometry) AS lat,
                ST_X(p.location::geometry) AS lng,
                n.neighborhood AS neighborhood_name, n.district AS district_name
            FROM properties p
            LEFT JOIN neighborhoods n ON p.neighborhood_id = n.id
            ORDER BY p.id DESC
        """)
    ).fetchall()

    neighborhoods = db.execute(
        text("""
            SELECT id, city, district, neighborhood
            FROM neighborhoods
            ORDER BY district, neighborhood
        """)
    ).fetchall()

    appointments = db.execute(
        text("""
            SELECT
                a.id, a.appointment_date, a.status, a.buyer_note, a.created_at,
                p.title AS property_title, p.id AS property_id
            FROM appointments a
            JOIN properties p ON a.property_id = p.id
            ORDER BY a.created_at DESC, a.id DESC
        """)
    ).fetchall()

    consult_requests = db.execute(
    text("""
        SELECT id, full_name, phone, status, created_at
        FROM consult_requests
        ORDER BY created_at DESC, id DESC
    """)
).fetchall()
    return templates.TemplateResponse(
        request=request,
        name="admin.html",
        context={
            "current_user": current_user,
            "is_admin": current_user.role == "admin",
            "all_properties": rows,
            "neighborhoods": neighborhoods,
            "appointments": appointments,
            "consult_requests": consult_requests
        },
    )
@app.post("/admin/add-property")
def add_property(
    request: Request,
    title: str = Form(...),
    price: float = Form(...),
    estimated_monthly_rent: Optional[str] = Form(None),
    gross_sqm: int = Form(...),
    net_sqm: int = Form(...),
    room_count: Optional[str] = Form("3+1"),
    building_age: int = Form(0),
    earthquake_regulation: str = Form("2018_sonrasi"),
    listing_type: str = Form("satilik"),
    property_type: str = Form("daire"),
    neighborhood_id: Optional[str] = Form(None),
    floor_location: Optional[str] = Form(None),
    heating_type: Optional[str] = Form(None),
    has_balcony: Optional[str] = Form(None),
    eids_tasinmaz_no: str = Form(...),
    address_detail: str = Form(...),
    lat: float = Form(...),
    lng: float = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    rent_val = (
        float(estimated_monthly_rent)
        if estimated_monthly_rent and estimated_monthly_rent.strip()
        else None
    )
    nid_val = int(neighborhood_id) if neighborhood_id and neighborhood_id.strip().isdigit() else 1
    balcony_val = True if has_balcony in ("1", "true", "on", "evet") else False
    clean_listing = listing_type if listing_type in ("satilik", "kiralik") else "satilik"
    clean_prop_type = (
        property_type if property_type in ("daire", "villa", "arsa", "is_yeri") else "daire"
    )

    db.execute(
        text("""
            INSERT INTO properties (
                user_id, neighborhood_id, eids_tasinmaz_no, is_eids_verified,
                title, listing_type, property_type, price,
                gross_sqm, net_sqm, room_count, building_age, earthquake_regulation,
                floor_location, heating_type, has_balcony,
                estimated_monthly_rent, location, address_detail, status
            ) VALUES (
                :user_id, :nid, :eids, FALSE,
                :title, :listing_type, :property_type, :price,
                :gross_sqm, :net_sqm, :room_count, :building_age, :eq_reg,
                :floor_location, :heating_type, :has_balcony,
                :rent, ST_SetSRID(ST_MakePoint(:lng, :lat), 4326), :address, 'onay_bekliyor'
            )
        """),
        {
            "user_id": current_user.id,
            "nid": nid_val,
            "eids": eids_tasinmaz_no.strip(),
            "title": title.strip(),
            "listing_type": clean_listing,
            "property_type": clean_prop_type,
            "price": price,
            "gross_sqm": gross_sqm,
            "net_sqm": net_sqm,
            "room_count": (room_count or "Belirtilmedi").strip(),
            "building_age": building_age,
            "eq_reg": earthquake_regulation,
            "floor_location": (floor_location or "").strip() or None,
            "heating_type": (heating_type or "").strip() or None,
            "has_balcony": balcony_val,
            "rent": rent_val,
            "lng": lng,
            "lat": lat,
            "address": address_detail.strip(),
        },
    )
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/approve/{property_id}")
def approve_property(property_id: int, request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    db.execute(
        text("""
            UPDATE properties
            SET status = 'aktif', is_eids_verified = TRUE
            WHERE id = :pid
        """),
        {"pid": property_id},
    )
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)


@app.get("/api/properties/{property_id}/slots")
def get_property_slots(property_id: int, date: str, db: Session = Depends(get_db)):
    rows = db.execute(
        text("""
            SELECT appointment_date, status
            FROM appointments
            WHERE property_id = :pid
              AND CAST(appointment_date AS TEXT) LIKE :dt_prefix
              AND status IN ('beklemede', 'onaylandi')
        """),
        {"pid": property_id, "dt_prefix": f"{date}%"},
    ).fetchall()

    booked_times = set()
    for r in rows:
        parts = str(r.appointment_date).split(" ")
        if len(parts) >= 2:
            booked_times.add(parts[1][:2] + ":00")

    all_hours = [
        "09:00", "10:00", "11:00", "12:00", "13:00",
        "14:00", "15:00", "16:00", "17:00", "18:00", "19:00",
    ]
    slots = [{"time": h, "available": h not in booked_times} for h in all_hours]
    return JSONResponse({"date": date, "slots": slots})


@app.get("/property/{property_id}")
def property_detail(property_id: int, request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    prop = db.execute(
        text("""
            SELECT
                p.*,
                u.full_name AS agent_name,
                u.phone AS agent_phone,
                n.neighborhood AS neighborhood_name,
                n.district AS district_name,
                ST_Y(p.location::geometry) AS lat,
                ST_X(p.location::geometry) AS lng
            FROM properties p
            JOIN users u ON p.user_id = u.id
            LEFT JOIN neighborhoods n ON p.neighborhood_id = n.id
            WHERE p.id = :pid
        """),
        {"pid": property_id},
    ).fetchone()

    if not prop:
        return RedirectResponse(url="/ilanlar", status_code=303)

    photos = db.execute(
        text("""
            SELECT url, is_cover FROM property_media
            WHERE property_id = :pid AND media_type = 'photo'
            ORDER BY is_cover DESC, sort_order ASC, id ASC
        """),
        {"pid": property_id},
    ).fetchall()

    return templates.TemplateResponse(
        request=request,
        name="details.html",
        context={
            "property": prop,
            "photos": photos,
            "current_user": current_user,
            "success": request.query_params.get("randevu") == "ok",
        },
    )


@app.api_route("/admin/delete/{property_id}", methods=["GET", "POST"])
def delete_property_admin(property_id: int, request: Request, db: Session = Depends(get_db)):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    for tbl in ["appointments", "property_media", "property_photos", "photos", "favorites", "property_features"]:
        try:
            db.execute(text(f"DELETE FROM {tbl} WHERE property_id = :pid"), {"pid": property_id})
            db.commit()
        except Exception:
            db.rollback()

    try:
        db.execute(text("DELETE FROM properties WHERE id = :pid"), {"pid": property_id})
        db.commit()
    except Exception as e:
        db.rollback()
        print("[SILME HATASI]", e)

    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/import-csv")
async def import_properties_csv(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    content = await file.read()
    text_data = content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text_data))
    inserted = 0

    for row in reader:
        title = (row.get("title") or "").strip()
        if not title:
            continue

        def to_int(val, default=None):
            try:
                v = str(val).strip()
                return int(float(v)) if v != "" else default
            except Exception:
                return default

        def to_float(val, default=None):
            try:
                v = str(val).strip().replace(",", ".")
                return float(v) if v != "" else default
            except Exception:
                return default

        def to_bool(val, default=False):
            v = str(val or "").strip().lower()
            if v in ("true", "1", "evet", "yes"):
                return True
            if v in ("false", "0", "hayir", "hayır", "no"):
                return False
            return default

        lat = to_float(row.get("lat"))
        lng = to_float(row.get("lng"))
        loc_sql = (
            "ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)"
            if (lat is not None and lng is not None)
            else "NULL"
        )

        sql = f"""
            INSERT INTO properties (
                user_id, neighborhood_id, title, description, listing_type,
                property_type, price, currency, gross_sqm, net_sqm,
                room_count, floor_location, total_floors, heating_type,
                has_balcony, building_age, earthquake_regulation, has_soil_survey,
                estimated_monthly_rent, location, address_detail,
                status, video_url
            ) VALUES (
                :user_id, :neighborhood_id, :title, :description, :listing_type,
                :property_type, :price, :currency, :gross_sqm, :net_sqm,
                :room_count, :floor_location, :total_floors, :heating_type,
                :has_balcony, :building_age, :earthquake_regulation, :has_soil_survey,
                :estimated_monthly_rent, {loc_sql}, :address_detail,
                :status, :video_url
            )
        """
        params = {
            "user_id": to_int(row.get("user_id"), current_user.id),
            "neighborhood_id": to_int(row.get("neighborhood_id"), 1),
            "title": title,
            "description": (row.get("description") or "").strip(),
            "listing_type": (row.get("listing_type") or "satilik").strip(),
            "property_type": (row.get("property_type") or "daire").strip(),
            "price": to_float(row.get("price"), 0),
            "currency": (row.get("currency") or "TRY").strip(),
            "gross_sqm": to_int(row.get("gross_sqm"), 100),
            "net_sqm": to_int(row.get("net_sqm"), 85),
            "room_count": (row.get("room_count") or "2+1").strip(),
            "floor_location": (row.get("floor_location") or "").strip() or None,
            "total_floors": to_int(row.get("total_floors"), 5),
            "heating_type": (row.get("heating_type") or "").strip() or None,
            "has_balcony": to_bool(row.get("has_balcony"), False),
            "building_age": to_int(row.get("building_age"), 5),
            "earthquake_regulation": (row.get("earthquake_regulation") or "2018_sonrasi").strip(),
            "has_soil_survey": to_bool(row.get("has_soil_survey"), True),
            "estimated_monthly_rent": to_float(row.get("estimated_monthly_rent"), 0),
            "lat": lat,
            "lng": lng,
            "address_detail": (row.get("address_detail") or "").strip(),
            "status": (row.get("status") or "aktif").strip(),
            "video_url": (row.get("video_url") or "").strip() or None,
        }
        try:
            db.execute(text(sql), params)
            db.commit()
            inserted += 1
        except Exception as e:
            db.rollback()
            print("[CSV SATIR HATASI]:", title, e)

    return RedirectResponse(url=f"/admin?imported={inserted}", status_code=303)


@app.post("/property/{property_id}/appointment")
def create_appointment(
    property_id: int,
    request: Request,
    full_name: str = Form(...),
    phone: str = Form(...),
    appointment_date: str = Form(...),
    appointment_time: str = Form(...),
    notes: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    prop_row = db.execute(
        text("SELECT user_id FROM properties WHERE id = :pid"),
        {"pid": property_id},
    ).fetchone()
    seller_val = prop_row.user_id if prop_row and prop_row.user_id is not None else 1
    current_u = None
    try:
        current_u = get_current_user(request, db)
    except Exception:
        current_u = None
    buyer_val = current_u.id if current_u is not None else seller_val
    full_dt = f"{appointment_date} {(appointment_time or '10:00')[:5]}:00"
    combined_note = f"Ad Soyad: {full_name.strip()} | Tel: {phone.strip()}"
    if notes and notes.strip():
        combined_note += f" | Not: {notes.strip()}"

    existing = db.execute(
        text("""
            SELECT id FROM appointments
            WHERE property_id = :pid
              AND CAST(appointment_date AS TEXT) LIKE :dt_match
              AND status IN ('beklemede', 'onaylandi')
        """),
        {
            "pid": property_id,
            "dt_match": f"{appointment_date} {(appointment_time or '10:00')[:2]}:%",
        },
    ).fetchone()

    if existing:
        return RedirectResponse(url=f"/property/{property_id}?dolu=1", status_code=303)

    db.execute(
        text("""
            INSERT INTO appointments (property_id, buyer_id, seller_id, appointment_date, status, buyer_note)
            VALUES (:pid, :bid, :sid, :dt, 'beklemede', :note)
        """),
        {
            "pid": property_id,
            "bid": buyer_val,
            "sid": seller_val,
            "dt": full_dt,
            "note": combined_note,
        },
    )
    db.commit()
    return RedirectResponse(url=f"/property/{property_id}?randevu=ok", status_code=303)


@app.post("/admin/appointments/{appointment_id}/status")
def update_appointment_status(
    appointment_id: int,
    request: Request,
    status: str = Form(...),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)
    if status in ("onaylandi", "reddedildi", "beklemede"):
        db.execute(
            text("UPDATE appointments SET status = :st WHERE id = :aid"),
            {"st": status, "aid": appointment_id},
        )
        db.commit()
    return RedirectResponse(url="/admin", status_code=303)
@app.post("/admin/add-neighborhood")
def add_neighborhood(
    request: Request,
    city: str = Form("Manisa"),
    district: str = Form(...),
    neighborhood: str = Form(...),
    avg_sqm_price: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    sqm_val = None
    if avg_sqm_price and avg_sqm_price.strip():
        try:
            sqm_val = float(avg_sqm_price.strip().replace(",", "."))
        except ValueError:
            sqm_val = None

    db.execute(
        text("""
            INSERT INTO neighborhoods (city, district, neighborhood, avg_sqm_price)
            VALUES (:city, :district, :neighborhood, :avg_sqm_price)
        """),
        {
            "city": (city or "Manisa").strip(),
            "district": district.strip(),
            "neighborhood": neighborhood.strip(),
            "avg_sqm_price": sqm_val,
        },
    )
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)
@app.post("/admin/update/{property_id}")
def update_property_admin(

    property_id: int,
    request: Request,
    title: str = Form(...),
    price: float = Form(...),
    estimated_monthly_rent: Optional[str] = Form(None),
    gross_sqm: int = Form(...),
    net_sqm: int = Form(...),
    room_count: Optional[str] = Form("3+1"),
    building_age: int = Form(0),
    earthquake_regulation: str = Form("2018_sonrasi"),
    listing_type: str = Form("satilik"),
    property_type: str = Form("daire"),
    neighborhood_id: Optional[str] = Form(None),
    floor_location: Optional[str] = Form(None),
    heating_type: Optional[str] = Form(None),
    has_balcony: Optional[str] = Form(None),
    eids_tasinmaz_no: str = Form(...),
    address_detail: str = Form(...),
    lat: Optional[str] = Form(None),
    lng: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":   
        return RedirectResponse(url="/admin", status_code=303)

    clean_listing = listing_type if listing_type in ("satilik", "kiralik") else "satilik"
    clean_prop_type = (
        property_type if property_type in ("daire", "villa", "arsa", "is_yeri") else "daire"
    )
    nid_val = int(neighborhood_id) if neighborhood_id and neighborhood_id.strip().isdigit() else None
    balcony_val = True if has_balcony in ("1", "true", "on", "evet") else False

    rent_val = None
    if estimated_monthly_rent and estimated_monthly_rent.strip():
        try:
            rent_val = float(estimated_monthly_rent.strip().replace(",", "."))
        except ValueError:
            rent_val = None
    elif clean_listing == "kiralik":
        rent_val = float(price)

    lat_val = None
    lng_val = None
    if lat and lng:
        try:
            lat_val = float(lat.strip().replace(",", "."))
            lng_val = float(lng.strip().replace(",", "."))
        except ValueError:
            lat_val, lng_val = None, None

    location_sql = (
        "location = ST_SetSRID(ST_MakePoint(:lng, :lat), 4326),"
        if (lat_val is not None and lng_val is not None)
        else ""
    )

    db.execute(
        text(f"""
            UPDATE properties
            SET
                title = :title,
                price = :price,
                estimated_monthly_rent = :rent,
                gross_sqm = :gross_sqm,
                net_sqm = :net_sqm,
                room_count = :room_count,
                building_age = :building_age,
                earthquake_regulation = :eq_reg,
                listing_type = :listing_type,
                property_type = :property_type,
                neighborhood_id = COALESCE(:nid, neighborhood_id),
                floor_location = :floor_location,
                heating_type = :heating_type,
                has_balcony = :has_balcony,
                eids_tasinmaz_no = :eids,
                address_detail = :address,
                {location_sql}
                updated_at = NOW()
            WHERE id = :pid
        """),
        {
            "pid": property_id,
            "title": title.strip(),
            "price": price,
            "rent": rent_val,
            "gross_sqm": gross_sqm,
            "net_sqm": net_sqm,
            "room_count": (room_count or "Belirtilmedi").strip(),
            "building_age": building_age,
            "eq_reg": earthquake_regulation,
            "listing_type": clean_listing,
            "property_type": clean_prop_type,
            "nid": nid_val,
            "floor_location": (floor_location or "").strip() or None,
            "heating_type": (heating_type or "").strip() or None,
            "has_balcony": balcony_val,
            "eids": eids_tasinmaz_no.strip(),
            "address": address_detail.strip(),
            "lat": lat_val,
            "lng": lng_val,
        },
    )
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)
@app.post("/admin/update/{property_id}")
def update_property_admin(
    property_id: int,
    request: Request,
    title: str = Form(...),
    price: float = Form(...),
    estimated_monthly_rent: Optional[str] = Form(None),
    gross_sqm: int = Form(...),
    net_sqm: int = Form(...),
    room_count: Optional[str] = Form("3+1"),
    building_age: int = Form(0),
    earthquake_regulation: str = Form("2018_sonrasi"),
    listing_type: str = Form("satilik"),
    property_type: str = Form("daire"),
    neighborhood_id: Optional[str] = Form(None),
    floor_location: Optional[str] = Form(None),
    heating_type: Optional[str] = Form(None),
    has_balcony: Optional[str] = Form(None),
    eids_tasinmaz_no: str = Form(...),
    address_detail: str = Form(...),
    lat: Optional[str] = Form(None),
    lng: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    clean_listing = listing_type if listing_type in ("satilik", "kiralik") else "satilik"
    clean_prop_type = (
        property_type if property_type in ("daire", "villa", "arsa", "is_yeri") else "daire"
    )
    nid_val = int(neighborhood_id) if neighborhood_id and neighborhood_id.strip().isdigit() else None
    balcony_val = True if has_balcony in ("1", "true", "on", "evet") else False

    rent_val = None
    if estimated_monthly_rent and estimated_monthly_rent.strip():
        try:
            rent_val = float(estimated_monthly_rent.strip().replace(",", "."))
        except ValueError:
            rent_val = None
    elif clean_listing == "kiralik":
        rent_val = float(price)

    lat_val = None
    lng_val = None
    if lat and lng:
        try:
            lat_val = float(lat.strip().replace(",", "."))
            lng_val = float(lng.strip().replace(",", "."))
        except ValueError:
            lat_val, lng_val = None, None

    location_sql = (
        "location = ST_SetSRID(ST_MakePoint(:lng, :lat), 4326),"
        if (lat_val is not None and lng_val is not None)
        else ""
    )

    db.execute(
        text(f"""
            UPDATE properties
            SET
                title = :title,
                price = :price,
                estimated_monthly_rent = :rent,
                gross_sqm = :gross_sqm,
                net_sqm = :net_sqm,
                room_count = :room_count,
                building_age = :building_age,
                earthquake_regulation = :eq_reg,
                listing_type = :listing_type,
                property_type = :property_type,
                neighborhood_id = COALESCE(:nid, neighborhood_id),
                floor_location = :floor_location,
                heating_type = :heating_type,
                has_balcony = :has_balcony,
                eids_tasinmaz_no = :eids,
                address_detail = :address,
                {location_sql}
                updated_at = NOW()
            WHERE id = :pid
        """),
        {
            "pid": property_id,
            "title": title.strip(),
            "price": price,
            "rent": rent_val,
            "gross_sqm": gross_sqm,
            "net_sqm": net_sqm,
            "room_count": (room_count or "Belirtilmedi").strip(),
            "building_age": building_age,
            "eq_reg": earthquake_regulation,
            "listing_type": clean_listing,
            "property_type": clean_prop_type,
            "nid": nid_val,
            "floor_location": (floor_location or "").strip() or None,
            "heating_type": (heating_type or "").strip() or None,
            "has_balcony": balcony_val,
            "eids": eids_tasinmaz_no.strip(),
            "address": address_detail.strip(),
            "lat": lat_val,
            "lng": lng_val,
        },
    )
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)    
@app.post("/admin/update/{property_id}")
def update_property_admin(
    property_id: int,
    request: Request,
    title: str = Form(...),
    price: float = Form(...),
    estimated_monthly_rent: Optional[str] = Form(None),
    gross_sqm: int = Form(...),
    net_sqm: int = Form(...),
    room_count: Optional[str] = Form("3+1"),
    building_age: int = Form(0),
    earthquake_regulation: str = Form("2018_sonrasi"),
    listing_type: str = Form("satilik"),
    property_type: str = Form("daire"),
    neighborhood_id: Optional[str] = Form(None),
    floor_location: Optional[str] = Form(None),
    heating_type: Optional[str] = Form(None),
    has_balcony: Optional[str] = Form(None),
    eids_tasinmaz_no: str = Form(...),
    address_detail: str = Form(...),
    lat: Optional[str] = Form(None),
    lng: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(request, db)
    if not current_user or current_user.role != "admin":
        return RedirectResponse(url="/login", status_code=303)

    clean_listing = listing_type if listing_type in ("satilik", "kiralik") else "satilik"
    clean_prop_type = (
        property_type if property_type in ("daire", "villa", "arsa", "is_yeri") else "daire"
    )
    nid_val = int(neighborhood_id) if neighborhood_id and neighborhood_id.strip().isdigit() else None
    balcony_val = True if has_balcony in ("1", "true", "on", "evet") else False

    rent_val = None
    if estimated_monthly_rent and estimated_monthly_rent.strip():
        try:
            rent_val = float(estimated_monthly_rent.strip().replace(",", "."))
        except ValueError:
            rent_val = None
    elif clean_listing == "kiralik":
        rent_val = float(price)

    lat_val = None
    lng_val = None
    if lat and lng:
        try:
            lat_val = float(lat.strip().replace(",", "."))
            lng_val = float(lng.strip().replace(",", "."))
        except ValueError:
            lat_val, lng_val = None, None

    location_sql = (
        "location = ST_SetSRID(ST_MakePoint(:lng, :lat), 4326),"
        if (lat_val is not None and lng_val is not None)
        else ""
    )

    db.execute(
        text(f"""
            UPDATE properties
            SET
                title = :title,
                price = :price,
                estimated_monthly_rent = :rent,
                gross_sqm = :gross_sqm,
                net_sqm = :net_sqm,
                room_count = :room_count,
                building_age = :building_age,
                earthquake_regulation = :eq_reg,
                listing_type = :listing_type,
                property_type = :property_type,
                neighborhood_id = COALESCE(:nid, neighborhood_id),
                floor_location = :floor_location,
                heating_type = :heating_type,
                has_balcony = :has_balcony,
                eids_tasinmaz_no = :eids,
                address_detail = :address,
                {location_sql}
                updated_at = NOW()
            WHERE id = :pid
        """),
        {
            "pid": property_id,
            "title": title.strip(),
            "price": price,
            "rent": rent_val,
            "gross_sqm": gross_sqm,
            "net_sqm": net_sqm,
            "room_count": (room_count or "Belirtilmedi").strip(),
            "building_age": building_age,
            "eq_reg": earthquake_regulation,
            "listing_type": clean_listing,
            "property_type": clean_prop_type,
            "nid": nid_val,
            "floor_location": (floor_location or "").strip() or None,
            "heating_type": (heating_type or "").strip() or None,
            "has_balcony": balcony_val,
            "eids": eids_tasinmaz_no.strip(),
            "address": address_detail.strip(),
            "lat": lat_val,
            "lng": lng_val,
        },
    )
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)



@app.post("/api/consult-request")
def create_consult_request(
    full_name: str = Form(...),
    phone: str = Form(...),
    db: Session = Depends(get_db),
):
    clean_name = full_name.strip()
    clean_phone = phone.strip()

    if not clean_name or not clean_phone:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Lütfen ad soyad ve telefon numarası girin."},
        )

    db.execute(
        text("""
            INSERT INTO consult_requests (full_name, phone, status, created_at)
            VALUES (:full_name, :phone, 'yeni', NOW())
        """),
        {"full_name": clean_name, "phone": clean_phone},
    )
    db.commit()
    return {"status": "ok", "message": "Talebiniz alındı! Danışmanımız en kısa sürede dönüş yapacaktır."}