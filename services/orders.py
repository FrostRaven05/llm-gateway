"""Pydantic is the single source of truth, with strict service-side validation."""
import os
import secrets
from fastapi import FastAPI, Header, HTTPException, Depends
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

class OrderStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    order_id: str = Field(pattern=r"^ORD-[A-Z]-[0-9]{4,12}$")

def create_order_app(service_token: str | None = None):
    token = service_token or os.environ.get("ORDER_SERVICE_TOKEN")
    if not token:
        raise RuntimeError("ORDER_SERVICE_TOKEN is required")
    app = FastAPI(title="Phase Two Orders")
    orders = {("tenant-a", "ORD-A-0001"): "shipped", ("tenant-b", "ORD-B-0001"): "pending"}

    def authenticate(authorization: str = Header(default="")):
        if not secrets.compare_digest(authorization, f"Bearer {token}"):
            raise HTTPException(401, "UNAUTHORIZED")

    @app.exception_handler(RequestValidationError)
    async def validation_error(_, __):
        return JSONResponse(status_code=422, content={"code": "INVALID_ARGUMENTS"})

    @app.get("/schema/order-status", dependencies=[Depends(authenticate)])
    async def schema():
        return OrderStatusInput.model_json_schema()

    @app.post("/orders/status", dependencies=[Depends(authenticate)])
    async def status(body: OrderStatusInput, x_tenant_id: str = Header()):
        value = orders.get((x_tenant_id, body.order_id))
        if value is None:
            raise HTTPException(404, "ORDER_NOT_FOUND")
        return {"order_id": body.order_id, "status": value}
    return app
