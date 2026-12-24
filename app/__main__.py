import uvicorn

from . import config

if __name__ == "__main__":
    print(f"Онлайн-запись: http://localhost:{config.PORT}")
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT)
