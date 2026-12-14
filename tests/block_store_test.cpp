#include "block_store.hpp"

#include <userver/engine/task/current_task.hpp>
#include <userver/fs/blocking/read.hpp>
#include <userver/fs/blocking/temp_directory.hpp>
#include <userver/fs/blocking/write.hpp>
#include <userver/utest/utest.hpp>

namespace mooncake {
namespace {

namespace blocking = userver::fs::blocking;

class Fixture {
public:
    explicit Fixture(std::size_t ram_limit_bytes = 0)
        : store_(dir_.GetPath(), userver::engine::current_task::GetTaskProcessor(), ram_limit_bytes) {}

    BlockStore& store() { return store_; }

    void Put(std::string_view key, std::string payload) {
        const auto checksum = Checksum(payload);
        store_.Put(key, std::move(payload), checksum);
    }

    void ExpectBlock(std::string_view key, std::string_view payload, Tier tier) {
        const auto block = store_.Get(key);
        ASSERT_TRUE(block) << key;
        EXPECT_EQ(block->tier, tier) << key;
        EXPECT_EQ(block->data, payload) << key;
    }

private:
    blocking::TempDirectory dir_ = blocking::TempDirectory::Create();
    BlockStore store_;
};

UTEST(BlockStore, ReadsFromRamThenFromSsd) {
    Fixture f;
    const std::string payload = "hello";
    f.store().Put("block-1", payload, Checksum(payload));

    auto block = f.store().Get("block-1");
    ASSERT_TRUE(block);
    EXPECT_EQ(block->tier, Tier::kRam);
    EXPECT_EQ(block->data, payload);

    f.store().DropFromRam("block-1");
    block = f.store().Get("block-1");
    ASSERT_TRUE(block);
    EXPECT_EQ(block->tier, Tier::kSsd);
    EXPECT_EQ(block->data, payload);
}

UTEST(BlockStore, MissingBlockIsNullopt) {
    Fixture f;
    EXPECT_FALSE(f.store().Get("absent"));
}

// Ключ с запрещенными символами, слишком длинный ключ и неверная сумма.
UTEST(BlockStore, RejectsBadKeyAndChecksum) {
    Fixture f;
    EXPECT_THROW(f.store().Put("../escape", "x", Checksum("x")), std::invalid_argument);
    EXPECT_THROW(f.store().Put(std::string(300, 'a'), "x", Checksum("x")), std::invalid_argument);
    EXPECT_THROW(f.store().Put("block-1", "corrupted", Checksum("expected")), std::invalid_argument);
    EXPECT_FALSE(f.store().Get("block-1"));
}

// Портим файл на диске, потом обрезаем его, и в обоих случаях блок не отдается.
UTEST(BlockStore, RejectsCorruptedSsdBlock) {
    Fixture f;
    const std::string payload = "hello";
    f.store().Put("block-1", payload, Checksum(payload));
    f.store().DropFromRam("block-1");

    const auto path = f.store().BlockPath("block-1");
    auto raw = blocking::ReadFileContents(path);
    raw.back() ^= 0x7f;
    blocking::RewriteFileContents(path, raw);
    EXPECT_THROW(f.store().Get("block-1"), CorruptedBlock);

    blocking::RewriteFileContents(path, raw.substr(0, 10));
    EXPECT_THROW(f.store().Get("block-1"), CorruptedBlock);
}

UTEST(BlockStore, EvictsLeastRecentlyUsedBlockAfterRamHit) {
    Fixture f{6};
    f.Put("a", "aaa");
    f.Put("b", "bbb");

    const auto retained = f.store().Get("a");
    ASSERT_TRUE(retained);
    ASSERT_EQ(retained->tier, Tier::kRam);
    f.Put("c", "ccc");

    f.ExpectBlock("b", "bbb", Tier::kSsd);
    f.ExpectBlock("a", "aaa", Tier::kRam);
    f.ExpectBlock("c", "ccc", Tier::kRam);
    f.Put("d", "ddd");
    f.ExpectBlock("a", "aaa", Tier::kSsd);
    EXPECT_EQ(retained->data, "aaa");
}

UTEST(BlockStore, AccountsForRewritesDropsAndOversizedBlocks) {
    Fixture f{5};
    f.Put("a", "aaa");
    f.Put("b", "bb");
    f.Put("a", "a");
    f.Put("c", "cc");
    f.ExpectBlock("b", "bb", Tier::kRam);
    f.ExpectBlock("a", "a", Tier::kRam);

    f.store().DropFromRam("c");
    f.Put("d", "dd");
    f.ExpectBlock("c", "cc", Tier::kSsd);
    f.ExpectBlock("b", "bb", Tier::kRam);
    f.ExpectBlock("a", "a", Tier::kRam);

    f.Put("a", "abcdef");
    f.Put("e", "e");
    f.ExpectBlock("a", "abcdef", Tier::kSsd);
    f.ExpectBlock("d", "dd", Tier::kRam);
    f.ExpectBlock("b", "bb", Tier::kRam);
    f.ExpectBlock("e", "e", Tier::kRam);
}

}  // namespace
}  // namespace mooncake
