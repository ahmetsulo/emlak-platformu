import json
from typing import Optional
from fastapi import FastAPI, Depends, Request, Form
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.database import get_db
from app.services.valuation import calculate_property_score

app = FastAPI(title="Yeni Nesil Emlak Platformu")
templates = Jinja2Templates(directory="app/templates")

@app.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    query = text("""
        SELECT 
            p.id, p.title, p.price, p.net_sqm, p.room_count, 
            p.earthquake_regulation, p.estimated_monthly_rent, p.address_detail,
            u.company_name,
            n.avg_sqm_price,
            ST_Y(p.location::geometry) AS lat,
            ST_X(p.location::geometry) AS lng
        FROM properties p
        JOIN users u ON p.user_id = u.id
        LEFT JOIN neighborhoods n ON p.neighborhood_id = n.id
        WHERE p.status = 'aktif'
        ORDER BY p.created_at DESC
    """)
    rows = db.execute(query).fetchall()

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
            "score": score
        }
        properties_list.append(prop_dict)
        properties_json.append({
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
            "pois_json": json.dumps(pois_json)
        }
    )

# --- ADMİN VE OFİS PANELİ ROTALARI ---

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