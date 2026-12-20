/**
 * @file receiver_impl.h
 * @author Denis Kudia (dkudja@gmail.com)
 * @brief
 * @version 0.1
 * @date 2025-10-15
 *
 * @copyright Copyright (c) 2025
 *
 */

#ifndef WIKI_RECEIVER_IMPL_H_
#define WIKI_RECEIVER_IMPL_H_

#include <algorithm>
#include <tuple>

#include "receiver.h"
#include "dict_class.h"

namespace wiki {

using dict_class = DictClass<dict_key, dict_val>;
using dict_type = std::pair<pID, std::shared_ptr<dict_class>>;

class ReceiverImpl : public Receiver {
public:

    /**
     * @brief Construct a new Receiver Impl object
     *
     */
    ReceiverImpl() {
        std::vector<std::string> vals = {"DataEvents", "ItemsExt", "ItemsExtNotUsed", "Attributes", "ItemClasses", "ItemSites", "ItemAliases"};
        //std::vector<std::string> vals = {"P31", "Item"};
        load_dict_list(vals);

        for_each(vals.begin(), vals.end(), [this](std::string& prop){
            dicts[prop] = std::make_shared<DictClass<dict_key, dict_val>>(prop);
        });

        dicts["DataEvents"]->set_load_at_start(false);
        dicts["DataEvents"]->set_ignore_dup_keys(false);

        //Both are keyed by a composite ID built from the item, so duplicates
        //inside one flush window collapse on their own.
        dicts["Attributes"]->set_load_at_start(false);
        dicts["Attributes"]->set_ignore_dup_keys(false);

        dicts["ItemClasses"]->set_load_at_start(false);
        dicts["ItemClasses"]->set_ignore_dup_keys(false);

        //keyed by item id, one row per item
        dicts["ItemSites"]->set_load_at_start(false);
        dicts["ItemSites"]->set_ignore_dup_keys(false);

        //keyed by item, language and name: several rows per item
        dicts["ItemAliases"]->set_load_at_start(false);
        dicts["ItemAliases"]->set_ignore_dup_keys(false);

        dicts["ItemsExt"]->set_load_at_start(true);
        dicts["ItemsExt"]->set_ignore_dup_keys(true);

        dicts["ItemsExtNotUsed"]->set_load_at_start(false);
        dicts["ItemsExtNotUsed"]->set_ignore_dup_keys(false);

        //we do not want to load Items dictionary because we do not expect duplicate values
        //Update: We disable "load at start" by default
        //dicts["ItemsExt"]->set_load_at_start(false);
    }

    /**
     * @brief Destroy the Receiver Impl object
     *
     */
    virtual ~ReceiverImpl() {
    }

    /**
     * @brief
     *
     * @return true
     * @return false
     */
    virtual bool save() override {
        std::for_each(dicts.begin(), dicts.end(), [](const dict_type& dict) {
                if(dict.second.get()){
                    dict.second->save();
                }
            });

        return true;
    }

    virtual void flush() override {
        std::for_each(dicts.begin(), dicts.end(), [](const dict_type& dict) {
                if(dict.second.get()){
                    dict.second->save(true);
                }
            });
    }

    /**
     * @brief
     *
     * @return true
     * @return false
     */
    virtual bool load() override {
        std::for_each(dicts.begin(), dicts.end(), [](const dict_type& dict) {
                if(dict.second.get()){
                    if(dict.second->get_load_at_start()){
                        dict.second->load();
                    }
                }
            });

        return true;
    }

    /**
     * @brief
     *
     * @param key
     * @param val
     */
    virtual void put_dictionary_value(const dict_key& d_key, const dict_key& key, const dict_val& val) override {
        if(!is_dictionary(d_key)){
            return;
        }

        dicts[d_key]->put(key, val);
    }

private:
    std::map<pID, std::shared_ptr<dict_class>> dicts;
};

}
#endif
