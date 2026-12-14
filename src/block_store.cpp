#include "block_store.hpp"

#include <algorithm>
#include <cctype>
#include <mutex>

#include <boost/filesystem/operations.hpp>

#include <userver/components/component_config.hpp>
#include <userver/components/component_context.hpp>
#include <userver/crypto/hash.hpp>
#include <userver/fs/read.hpp>
#include <userver/fs/write.hpp>
#include <userver/utils/encoding/hex.hpp>
#include <userver/yaml_config/merge_schemas.hpp>

namespace mooncake {

namespace {

constexpr std::size_t kDigestSize = 32;
constexpr std::size_t kMaxKeySize = 128;

bool IsKeyChar(unsigned char c) { return std::isalnum(c) || c == '.' || c == '_' || c == '-'; }

void ValidateKey(std::string_view key) {
    if (key.empty() || key.size() > kMaxKeySize || !std::ranges::all_of(key, IsKeyChar)) {
        throw std::invalid_argument("invalid block key");
    }
}

std::string Digest(std::string_view data) {
    return userver::crypto::hash::Sha256(data, userver::crypto::hash::OutputEncoding::kBinary);
}

}  // namespace

std::string Checksum(std::string_view data) { return userver::crypto::hash::Sha256(data); }

BlockStore::BlockStore(
    std::string data_dir,
    userver::engine::TaskProcessor& fs_task_processor,
    std::size_t ram_limit_bytes
)
    : data_dir_(std::move(data_dir)), fs_task_processor_(fs_task_processor), ram_limit_bytes_(ram_limit_bytes) {
    userver::fs::CreateDirectories(fs_task_processor_, data_dir_);
}

void BlockStore::Memory::Put(std::string key, std::string data, std::size_t limit) {
    if (limit == 0) {
        blocks.insert_or_assign(std::move(key), Entry{std::move(data), {}});
        return;
    }

    const auto size = data.size();
    if (size > limit) {
        if (const auto it = blocks.find(key); it != blocks.end()) {
            EraseTracked(it);
        }
        return;
    }

    const auto [it, inserted] = blocks.try_emplace(std::move(key));
    if (inserted) {
        try {
            recency.push_front(it->first);
        } catch (...) {
            blocks.erase(it);
            throw;
        }
        it->second.recency = recency.begin();
    } else {
        bytes -= it->second.data.size();
        recency.splice(recency.begin(), recency, it->second.recency);
    }

    while (bytes > limit - size) {
        EraseTracked(blocks.find(recency.back()));
    }
    it->second.data = std::move(data);
    bytes += size;
}

void BlockStore::Memory::EraseTracked(Blocks::iterator entry) {
    bytes -= entry->second.data.size();
    recency.erase(entry->second.recency);
    blocks.erase(entry);
}

void BlockStore::Put(std::string_view key, std::string data, std::string_view expected_checksum) {
    ValidateKey(key);

    const auto digest = Digest(data);
    if (const auto actual = userver::utils::encoding::ToHex(digest); actual != expected_checksum) {
        throw std::invalid_argument(fmt::format("checksum mismatch: expected {}, got {}", expected_checksum, actual));
    }

    // Для одного ключа публикуем копии на диске и в RAM в одном порядке.
    auto key_mutex = writes_.GetMutexForKey(key);
    const std::lock_guard write_lock(key_mutex);

    // В файле сначала sha256, потом данные.
    userver::fs::RewriteFileContentsAtomically(
        fs_task_processor_,
        BlockPath(key),
        digest + data,
        boost::filesystem::perms::owner_read | boost::filesystem::perms::owner_write
    );

    auto memory = memory_.UniqueLock();
    memory->Put(std::string(key), std::move(data), ram_limit_bytes_);
}

std::optional<Block> BlockStore::Get(std::string_view key) const {
    ValidateKey(key);

    const std::string cache_key(key);
    if (ram_limit_bytes_ == 0) {
        const auto memory = memory_.SharedLock();
        if (const auto it = memory->blocks.find(cache_key); it != memory->blocks.end()) {
            return Block{it->second.data, Tier::kRam};
        }
    } else {
        const auto memory = memory_.UniqueLock();
        if (const auto it = memory->blocks.find(cache_key); it != memory->blocks.end()) {
            memory->recency.splice(memory->recency.begin(), memory->recency, it->second.recency);
            return Block{it->second.data, Tier::kRam};
        }
    }

    const auto path = BlockPath(key);
    if (!userver::fs::FileExists(fs_task_processor_, path)) {
        return std::nullopt;
    }

    auto raw = userver::fs::ReadFileContents(fs_task_processor_, path);
    if (raw.size() < kDigestSize) {
        throw CorruptedBlock(fmt::format("block {} is truncated", key));
    }

    const std::string_view stored_digest = std::string_view(raw).substr(0, kDigestSize);
    const std::string_view data = std::string_view(raw).substr(kDigestSize);
    if (Digest(data) != stored_digest) {
        throw CorruptedBlock(fmt::format("block {} checksum mismatch", key));
    }

    raw.erase(0, kDigestSize);
    return Block{std::move(raw), Tier::kSsd};
}

void BlockStore::DropFromRam(std::string_view key) {
    auto memory = memory_.UniqueLock();
    if (const auto it = memory->blocks.find(std::string(key)); it != memory->blocks.end()) {
        if (ram_limit_bytes_ == 0) {
            memory->blocks.erase(it);
        } else {
            memory->EraseTracked(it);
        }
    }
}

std::string BlockStore::BlockPath(std::string_view key) const { return fmt::format("{}/{}.block", data_dir_, key); }

BlockStoreComponent::BlockStoreComponent(
    const userver::components::ComponentConfig& config,
    const userver::components::ComponentContext& context
)
    : ComponentBase(config, context),
      store_(
          config["data-dir"].As<std::string>(),
          context.GetTaskProcessor(config["fs-task-processor"].As<std::string>()),
          config["ram-limit-bytes"].As<std::size_t>(0)
      ) {}

userver::yaml_config::Schema BlockStoreComponent::GetStaticConfigSchema() {
    return userver::yaml_config::MergeSchemas<ComponentBase>(R"(
type: object
description: RAM + file-backed SSD block store
additionalProperties: false
properties:
    data-dir:
        type: string
        description: directory with block files
    fs-task-processor:
        type: string
        description: task processor for file I/O
    ram-limit-bytes:
        type: integer
        minimum: 0
        description: maximum total payload bytes in RAM, 0 disables the limit
)");
}

}  // namespace mooncake
