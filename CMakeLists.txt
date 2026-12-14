cmake_minimum_required(VERSION 3.24)
project(mooncake CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

set(USERVER_FEATURE_CHAOTIC_OPENAPI OFF)
set(USERVER_FEATURE_JEMALLOC OFF)
set(USERVER_FEATURE_TESTSUITE OFF)
set(USERVER_CHECK_PACKAGE_VERSIONS OFF)

if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  set(Boost_USE_STATIC_LIBS ON)
  find_package(Boost 1.83.0 EXACT CONFIG QUIET COMPONENTS
    atomic program_options filesystem regex locale iostreams context coroutine stacktrace_basic)
  if(NOT Boost_FOUND)
    message(FATAL_ERROR "Linux builds require system Boost 1.83.0 with the components listed in README.md.")
  endif()
  set(BOOST_CPM OFF CACHE BOOL "Use CPM for Boost" FORCE)
  set(USERVER_FORCE_DOWNLOAD_BOOST OFF CACHE BOOL "Force download of Boost" FORCE)
  set(USERVER_DOWNLOAD_PACKAGE_BOOST OFF CACHE BOOL "Allow download of Boost" FORCE)
  set(USERVER_FEATURE_UBOOST_CORO OFF CACHE BOOL "Use vendored Boost.Context" FORCE)
endif()

include(FetchContent)
FetchContent_Declare(userver
  GIT_REPOSITORY https://github.com/userver-framework/userver.git
  GIT_TAG v3.2
  GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(userver)
userver_setup_environment()

if(NOT TARGET Boost::filesystem)
  find_package(Boost CONFIG REQUIRED COMPONENTS filesystem)
endif()

add_library(mooncake_objs OBJECT
  src/block_store.cpp
  src/block_handler.cpp)
target_include_directories(mooncake_objs PUBLIC src)
target_link_libraries(mooncake_objs PUBLIC userver::core Boost::filesystem)

add_executable(cache_node src/main.cpp)
target_link_libraries(cache_node PRIVATE mooncake_objs)

add_executable(block_store_test tests/block_store_test.cpp)
target_link_libraries(block_store_test PRIVATE mooncake_objs userver::utest)
add_google_tests(block_store_test)
