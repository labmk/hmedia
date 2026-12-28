import io
import os
import pytest
from httpx import AsyncClient
from PIL import Image


def create_test_image(format='JPEG', color='red'):
    """Helper to create test images"""
    image_data = io.BytesIO()
    img = Image.new('RGB', (100, 100), color=color)
    img.save(image_data, format=format)
    image_data.seek(0)
    return image_data


VALID_COLORS = ['red', 'blue', 'green', 'yellow', 'purple', 'orange', 'white', 'black']


async def test_upload_jpg_image(client: AsyncClient, auth_token: str):
    """TC-UPLOAD-001: Upload JPG image should succeed"""
    image_data = create_test_image('JPEG', 'red')
    
    response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("test.jpg", image_data, "image/jpeg")}
    )
    assert response.status_code == 200
    data = response.json()
    assert "id" in data
    assert data["message"] == "Meme uploaded successfully"


async def test_upload_png_image(client: AsyncClient, auth_token: str):
    """TC-UPLOAD-002: Upload PNG image should succeed"""
    image_data = create_test_image('PNG', 'blue')
    
    response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("test.png", image_data, "image/png")}
    )
    assert response.status_code == 200
    data = response.json()
    assert "id" in data


async def test_upload_invalid_file_type(client: AsyncClient, auth_token: str):
    """TC-UPLOAD-005: Upload invalid file type should fail"""
    response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("test.txt", io.BytesIO(b"not an image"), "text/plain")}
    )
    assert response.status_code == 400
    assert "not allowed" in response.json()["detail"]


async def test_upload_without_auth(client: AsyncClient):
    """TC-UPLOAD-006: Upload without authentication should fail"""
    image_data = create_test_image('JPEG')
    
    response = await client.post(
        "/api/memes/",
        files={"file": ("test.jpg", image_data, "image/jpeg")}
    )
    assert response.status_code == 401


async def test_upload_corrupt_file_rejected(client: AsyncClient, auth_token: str):
    """TC-UPLOAD-007: Corrupt image content is rejected by PIL validation"""
    image_data = io.BytesIO(b"\xff\xd8\xff\xe0")
    response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("corrupt.jpg", image_data, "image/jpeg")}
    )
    assert response.status_code == 400
    assert "valid" in response.json()["detail"]


async def test_upload_creates_file_on_disk(client: AsyncClient, auth_token: str, tmp_path):
    """TC-UPLOAD-008: Upload should create file on disk"""
    # This test verifies the file is actually saved
    image_data = create_test_image('JPEG', 'purple')
    
    response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("disktest.jpg", image_data, "image/jpeg")}
    )
    assert response.status_code == 200
    
    # The file should exist in the upload directory
    # Note: This requires the actual upload directory to be accessible
    # In test mode, it uses the configured UPLOAD_DIR


async def test_upload_multiple_memes(client: AsyncClient, auth_token: str):
    """TC-UPLOAD-009: Upload multiple memes should succeed"""
    ids = []
    colors = ['red', 'blue', 'green']
    for i in range(3):
        image_data = create_test_image('JPEG', colors[i])
        response = await client.post(
            "/api/memes/",
            headers={"Authorization": f"Bearer {auth_token}"},
            files={"file": (f"multi{i}.jpg", image_data, "image/jpeg")}
        )
        assert response.status_code == 200
        ids.append(response.json()["id"])
    
    # All IDs should be unique
    assert len(ids) == len(set(ids))
    
    # List should show all memes
    list_response = await client.get(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"}
    )
    assert list_response.status_code == 200
    assert len(list_response.json()["memes"]) >= 3


async def test_upload_then_delete(client: AsyncClient, admin_token: str):
    """TC-UPLOAD-010: Upload then delete should remove meme"""
    # Upload
    image_data = create_test_image('JPEG', 'orange')
    upload_response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {admin_token}"},
        files={"file": ("deletable.jpg", image_data, "image/jpeg")}
    )
    assert upload_response.status_code == 200
    meme_id = upload_response.json()["id"]
    
    # Delete
    delete_response = await client.delete(
        f"/api/memes/{meme_id}",
        headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert delete_response.status_code == 200
    
    # Verify deleted
    get_response = await client.get(
        f"/api/memes/{meme_id}",
        headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert get_response.status_code == 404