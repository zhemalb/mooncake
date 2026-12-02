#pragma once

#include <cstddef>
#include <list>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>

#include <userver/components/component_base.hpp>
#include <userver/concurrent/mutex_set.hpp>
#include <userver/concurrent/variable.hpp>
#include <userver/engine/shared_mutex.hpp>
#include <userver/engine/task/task_processor_fwd.hpp>

namespace mooncake {

enum class Tier { kRam, kSsd, kRemote };

constexpr std::string_view ToString(Tier tier) {
    switch (tier) {
        case Tier::kRam:
            return "ram";
        case Tier::kSsd:
            return "ssd";
        case Tier::kRemote:
            return "remote";
    }
    return "unknown";
}

struct Block {
    std::string data;
    Tier tier;
};

class CorruptedBlock : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

std::string Checksum(std::string_view data);

class BlockStore final {
public:
    BlockStore(
        std::string data_dir,
        userver::engine::TaskProcessor& fs_task_processor,
        std::size_t ram_limit_bytes = 0
    );

    void Put(std::string_view key, std::string data, std::string_view expected_checksum);
    std::optional<Block> Get(std::string_view key) const;
    void DropFromRam(std::string_view key);

    std::string BlockPath(std::string_view key) const;

private:
    struct Memory {
        struct Entry {
            std::string data;
            std::list<std::string>::iterator recency;
        };

        using Blocks = std::unordered_map<std::string, Entry>;

        void Put(std::string key, std::string data, std::size_t limit);
        void EraseTracked(Blocks::iterator entry);

        Blocks blocks;
        // Заполняем очередь и считаем байты только при включённом лимите.
        mutable std::list<std::string> recency;
        std::size_t bytes = 0;
    };

    std::string data_dir_;
    userver::engine::TaskProcessor& fs_task_processor_;
    const std::size_t ram_limit_bytes_;
    userver::concurrent::MutexSet<std::string_view> writes_;
    userver::concurrent::Variable<Memory, userver::engine::SharedMutex> memory_;
};

class BlockStoreComponent final : public userver::components::ComponentBase {
public:
    static constexpr std::string_view kName = "block-store";

    BlockStoreComponent(
        const userver::components::ComponentConfig& config,
        const userver::components::ComponentContext& context
    );

    BlockStore& GetStore() { return store_; }

    static userver::yaml_config::Schema GetStaticConfigSchema();

private:
    BlockStore store_;
};

}  // namespace mooncake

template <>
inline constexpr bool userver::components::kHasValidate<mooncake::BlockStoreComponent> = true;
