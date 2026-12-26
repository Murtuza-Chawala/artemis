/* Runs a compute shader on the first Vulkan device that isn't the CPU and checks
 * every number it returns. Usage: compute SHADER.spv RUNS */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <vulkan/vulkan.h>

#define COUNT (1u << 20)
#define STEPS 4000u
#define DO(call) do { VkResult r_ = (call); if (r_) { fprintf(stderr, "%s: error %d\n", #call, r_); return 1; } } while (0)

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    static uint32_t code[65536];
    FILE *file = fopen(argv[1], "rb");
    if (!file) return 2;
    size_t bytes = fread(code, 1, sizeof code, file);
    int runs = atoi(argv[2]);

    VkInstance instance;
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_1};
    DO(vkCreateInstance(&(VkInstanceCreateInfo){.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app}, NULL, &instance));
    VkPhysicalDevice all[8], gpu = NULL;
    uint32_t count = 8;
    vkEnumeratePhysicalDevices(instance, &count, all);
    VkPhysicalDeviceProperties about;
    for (uint32_t i = 0; i < count && !gpu; i++) {
        vkGetPhysicalDeviceProperties(all[i], &about);
        if (about.deviceType != VK_PHYSICAL_DEVICE_TYPE_CPU) gpu = all[i];
    }
    if (!gpu) { fprintf(stderr, "no GPU\n"); return 1; }

    VkQueueFamilyProperties families[16];
    uint32_t family = 0, total = 16;
    vkGetPhysicalDeviceQueueFamilyProperties(gpu, &total, families);
    while (family < total && !(families[family].queueFlags & VK_QUEUE_COMPUTE_BIT)) family++;
    float priority = 1;
    VkDeviceQueueCreateInfo wanted = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = family, .queueCount = 1, .pQueuePriorities = &priority};
    VkDevice device;
    DO(vkCreateDevice(gpu, &(VkDeviceCreateInfo){.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &wanted}, NULL, &device));
    VkQueue queue;
    vkGetDeviceQueue(device, family, 0, &queue);

    VkBuffer buffer;
    DO(vkCreateBuffer(device, &(VkBufferCreateInfo){.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = COUNT * 4, .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT}, NULL, &buffer));
    VkMemoryRequirements needs;
    vkGetBufferMemoryRequirements(device, buffer, &needs);
    VkPhysicalDeviceMemoryProperties kinds;
    vkGetPhysicalDeviceMemoryProperties(gpu, &kinds);
    /* Cached, or the CPU needs 0.2 s to read the numbers once. */
    uint32_t kind = 0, flags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT | VK_MEMORY_PROPERTY_HOST_CACHED_BIT;
    while (kind < kinds.memoryTypeCount && !((needs.memoryTypeBits >> kind & 1) && (kinds.memoryTypes[kind].propertyFlags & flags) == flags)) kind++;
    VkDeviceMemory memory;
    DO(vkAllocateMemory(device, &(VkMemoryAllocateInfo){.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = needs.size, .memoryTypeIndex = kind}, NULL, &memory));
    DO(vkBindBufferMemory(device, buffer, memory, 0));
    uint32_t *numbers;
    DO(vkMapMemory(device, memory, 0, VK_WHOLE_SIZE, 0, (void **)&numbers));

    VkDescriptorSetLayoutBinding binding = {.descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayout set_layout;
    DO(vkCreateDescriptorSetLayout(device, &(VkDescriptorSetLayoutCreateInfo){.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1, .pBindings = &binding}, NULL, &set_layout));
    VkPushConstantRange range = {VK_SHADER_STAGE_COMPUTE_BIT, 0, 8};
    VkPipelineLayout layout;
    DO(vkCreatePipelineLayout(device, &(VkPipelineLayoutCreateInfo){.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &set_layout, .pushConstantRangeCount = 1, .pPushConstantRanges = &range}, NULL, &layout));
    VkShaderModule shader;
    DO(vkCreateShaderModule(device, &(VkShaderModuleCreateInfo){.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = bytes, .pCode = code}, NULL, &shader));
    VkComputePipelineCreateInfo make = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .layout = layout,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = shader, .pName = "main"}};
    VkPipeline pipeline;
    DO(vkCreateComputePipelines(device, NULL, 1, &make, NULL, &pipeline));
    VkDescriptorPoolSize size = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1};
    VkDescriptorPool sets;
    DO(vkCreateDescriptorPool(device, &(VkDescriptorPoolCreateInfo){.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &size}, NULL, &sets));
    VkDescriptorSet set;
    DO(vkAllocateDescriptorSets(device, &(VkDescriptorSetAllocateInfo){.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = sets, .descriptorSetCount = 1, .pSetLayouts = &set_layout}, &set));
    VkDescriptorBufferInfo whole = {buffer, 0, VK_WHOLE_SIZE};
    vkUpdateDescriptorSets(device, 1, &(VkWriteDescriptorSet){.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &whole}, 0, NULL);
    VkCommandPool pool;
    DO(vkCreateCommandPool(device, &(VkCommandPoolCreateInfo){.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = family}, NULL, &pool));
    VkCommandBuffer commands;
    DO(vkAllocateCommandBuffers(device, &(VkCommandBufferAllocateInfo){.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1}, &commands));

    /* All steps at once: x * power + sum */
    uint32_t power = 1, sum = 0;
    for (uint32_t i = 0; i < STEPS; i++) { sum = sum * 1664525u + 1013904223u; power *= 1664525u; }

    for (int run = 0; run < runs; run++) {
        uint32_t push[2] = {(uint32_t)run * 7919u, STEPS};
        DO(vkBeginCommandBuffer(commands, &(VkCommandBufferBeginInfo){.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO}));
        vkCmdBindPipeline(commands, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
        vkCmdBindDescriptorSets(commands, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &set, 0, NULL);
        vkCmdPushConstants(commands, layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, push);
        vkCmdDispatch(commands, COUNT / 256, 1, 1);
        VkMemoryBarrier barrier = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT};
        vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &barrier, 0, NULL, 0, NULL);
        DO(vkEndCommandBuffer(commands));
        DO(vkQueueSubmit(queue, 1, &(VkSubmitInfo){.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &commands}, NULL));
        DO(vkQueueWaitIdle(queue));
        for (uint32_t i = 0; i < COUNT; i++)
            if (numbers[i] != (i + push[0]) * power + sum) { fprintf(stderr, "run %d: number %u is wrong\n", run, i); return 1; }
    }
    printf("%d runs of %u numbers are correct on %s\n", runs, COUNT, about.deviceName);
    return 0;
}
