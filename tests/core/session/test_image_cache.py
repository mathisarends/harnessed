from dataclasses import replace

from harnessed.models import (
    ImageDetail,
    ImagePart,
    ImageReference,
    MemoryAssets,
    ModelRequest,
    UserMessage,
)
from harnessed.sessions.images import SessionImages
from tests._images import inline


class CountingAssets(MemoryAssets):
    def __init__(self):
        super().__init__()
        self.reads = 0

    async def read(self, ref):
        self.reads += 1
        return await super().read(ref)


async def retained(images, *payloads) -> UserMessage:
    return await images.retain_message(UserMessage(tuple(inline(data) for data in payloads)))


async def test_cache_is_byte_bounded_reuses_active_images_and_bypasses_large_images():
    store = CountingAssets()
    images = SessionImages(store, cache_bytes=100)
    first = ModelRequest((await retained(images, b"a" * 30),))
    await images.resolve(first)
    await images.resolve(first)
    assert store.reads == 0
    second = ModelRequest((await retained(images, b"b" * 30),))
    await images.resolve(second)
    assert store.reads == 0
    await images.resolve(first)
    assert store.reads == 1, "The second image must evict the first"
    large = ModelRequest((await retained(images, b"c" * 100),))
    await images.resolve(large)
    await images.resolve(large)
    assert store.reads == 3, "An image above the byte limit is never cached"
    await images.resolve(first)
    assert store.reads == 3, "A large image must not evict a cached one"
    images.clear()
    await images.resolve(first)
    assert store.reads == 4


async def test_small_cache_does_not_reread_warm_tail_or_repeated_oversized_image():
    store = CountingAssets()
    images = SessionImages(store, cache_bytes=100)
    first = await retained(images, b"a" * 30)
    second = await retained(images, b"b" * 30)
    await images.resolve(ModelRequest((UserMessage((*first.content, *second.content)),)))
    assert store.reads == 1
    large = await retained(images, b"c" * 100)
    wire = await images.resolve(ModelRequest((UserMessage((*large.content, *large.content)),)))
    assert store.reads == 2
    assert wire.messages[0].content[0].url is wire.messages[0].content[1].url


async def test_tiny_images_also_have_a_bounded_cache_entry_count():
    store = CountingAssets()
    images = SessionImages(store)
    messages = [await retained(images, index.to_bytes(2)) for index in range(300)]
    await images.resolve(ModelRequest(tuple(messages[-256:])))
    assert store.reads == 0
    await images.resolve(ModelRequest(tuple(messages[:44])))
    assert store.reads == 44


async def test_text_requests_preserve_identity_without_storage_access():
    store = CountingAssets()
    images = SessionImages(store)
    request = ModelRequest((UserMessage("text"),))
    assert await images.retain_request(request) is request
    assert await images.resolve(request) is request
    assert store.reads == 0


async def test_external_urls_remain_external_and_reference_detail_does_not_duplicate_bytes(
    tmp_path,
):
    store = MemoryAssets()
    images = SessionImages(store)
    remote = UserMessage((ImagePart("https://example.test/frame.png"),))
    assert await images.retain_message(remote) is remote
    ref = await store.put(b"pixels", media_type="image/png")
    first = ImageReference(ref, ImageDetail.LOW)
    request = ModelRequest((UserMessage((first, replace(first, detail=ImageDetail.HIGH))),))
    resolved = await images.resolve(request)
    assert [part.detail for part in resolved.messages[0].content] == [
        ImageDetail.LOW,
        ImageDetail.HIGH,
    ]
    assert len(store.snapshot()) == 1
